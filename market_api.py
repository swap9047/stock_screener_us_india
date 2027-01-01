"""The screener's numbers for other apps: a catalog of the metrics another app may read, the
public part of a row, and a live computation for any ticker.

Two consumers, one set of rules:
  - publish_market.py writes rows into the knowledge graph's database (Supabase), where the
    research library's Q&A and Claude chat read them;
  - api/market.py (deployed on Vercel) computes a ticker the database doesn't hold yet.

Only fields named in METRIC_GROUPS ever leave this repo -- a whitelist, so a field added to the
row dict later stays private until someone adds it here on purpose. Never add the watchlist a
ticker sits in (`market`), notes, flags, `interested` or custom columns: those say what is held.
The one hand-written field published is the owner's thesis (`thesis` group, 2026-12-20), by the
owner's choice.

Computation is stock_data.fetch_snapshot itself, the same function the dashboard's snapshot comes
from, so a number here can never drift from the one on screen. Nothing in this module imports
Streamlit or the AI pipelines, so the Vercel function stays small.
"""

import time
from datetime import datetime, timezone

import stock_data

# group -> (title, [(field, label, unit, description)]). Labels follow stock_data.
# get_filterable_metrics (the moving-average ones are filled in from the settings by catalog()).
# Units: "price" is in the listing's currency, "money" a large amount in that currency (a market cap,
# in rupees or dollars, never crore or millions), "%" a percent, "pp" percentage points, "x" a
# multiple, "" a label or count.
METRIC_GROUPS = {
    "price": ("Price", [
        ("last_close", "Last Close", "price", "Most recent daily close."),
        ("pct_change_1d", "% Chg", "%", "1-day close-to-close change."),
        ("data_end", "Data Thru", "", "Date of the latest daily bar."),
    ]),
    "returns": ("Returns", [
        ("perf_1w", "Perf 1W %", "%", "Price return over 1 week (5 sessions)."),
        ("perf_ytd", "Perf YTD %", "%", "Price return this calendar year, against the previous year's last close."),
        ("perf_1m", "Perf 1M %", "%", "Price return over ~1 month (22 sessions)."),
        ("perf_3m", "Perf 3M %", "%", "Price return over ~3 months (63 sessions)."),
        ("perf_6m", "Perf 6M %", "%", "Price return over ~6 months (126 sessions)."),
        ("perf_1y", "Perf 1Y %", "%", "Price return over ~1 year (252 sessions)."),
        ("perf_3y", "Perf 3Y %", "%", "Price return over ~3 years (756 sessions)."),
        ("rel_ret_1d_index", "1D Ret vs Index", "pp", "1-day return minus its index's (Nifty 500 for India, S&P 500 for US)."),
        ("rel_ret_1w_index", "1W Ret vs Index", "pp", "1-week return minus its index's (Nifty 500 for India, S&P 500 for US)."),
        ("rel_ret_1m_index", "1M Ret vs Index", "pp", "1-month return minus its index's."),
        ("rel_ret_6m_index", "6M Ret vs Index", "pp", "6-month return minus its index's."),
    ]),
    "moving_averages": ("Moving averages", [
        ("ema10", "{w_fast} WEMA", "price", "Weekly EMA, fast period."),
        ("ema20", "{w_mid} WEMA", "price", "Weekly EMA, medium period."),
        ("ema40", "{w_slow} WEMA", "price", "Weekly EMA, slow period (the one Trend and Tech Uptrend use)."),
        ("ema10_daily", "{d_fast} DSMA", "price", "Daily SMA, fast period."),
        ("ema50", "{d_mid} DSMA", "price", "Daily SMA, medium period."),
        ("ema200", "{d_slow} DSMA", "price", "Daily SMA, slow period."),
        ("below_10", "Below {w_fast} WEMA", "", "True when the close is below the fast weekly EMA."),
        ("below_20", "Below {w_mid} WEMA", "", "True when the close is below the medium weekly EMA."),
        ("below_40", "Below {w_slow} WEMA", "", "True when the close is below the slow weekly EMA."),
        ("below_50", "Below {d_mid} DSMA", "", "True when the close is below the medium daily SMA."),
        ("below_200", "Below {d_slow} DSMA", "", "True when the close is below the slow daily SMA."),
        ("crossed_above_40", "Crossed above {w_slow} WEMA", "", "Crossed above the slow weekly EMA on the latest bar."),
        ("crossed_below_40", "Crossed below {w_slow} WEMA", "", "Crossed below the slow weekly EMA on the latest bar."),
        ("crossed_above_200", "Crossed above {d_slow} DSMA", "", "Crossed above the slow daily SMA on the latest bar."),
        ("crossed_below_200", "Crossed below {d_slow} DSMA", "", "Crossed below the slow daily SMA on the latest bar."),
        ("gc_weeks_10_30", "10/30 W Golden Cross (weeks ago)", "", "Weeks since the 10-week EMA crossed above the 30-week EMA."),
    ]),
    "momentum": ("Momentum", [
        ("rsi14_daily", "RSI-D", "", "Daily RSI (14). 30 or less oversold, 70 or more overbought."),
        ("rsi14_weekly", "RSI-W", "", "Weekly RSI (14)."),
        ("rsi14_monthly", "RSI-M", "", "Monthly RSI (14)."),
        ("rsi12_monthly", "RSI-M (12)", "", "Monthly RSI at period 12."),
        ("adx_weekly_14", "ADX-W", "", "Weekly ADX (14): trend strength, not direction. 25+ trending, under 20 chop."),
        ("adx_monthly_12", "ADX-M", "", "Monthly ADX (12)."),
    ]),
    "relative_strength": ("Relative strength", [
        ("rs_daily", "RS-D", "", "Mansfield relative strength vs its index, daily. Positive = outperforming."),
        ("rs_weekly", "RS-W", "", "Mansfield relative strength vs its index, weekly."),
        ("rs_monthly", "RS-M", "", "Mansfield relative strength vs its index, monthly."),
        ("index_name", "Index", "", "The index it is measured against."),
    ]),
    "trend": ("Trend signals", [
        ("trend", "Trend", "", "Strong Uptrend / Uptrend / Mixed / Downtrend / Strong Downtrend, from price vs the slow WEMA, its slope, fast vs slow WEMA and weekly RS."),
        ("tech_uptrend", "Tech Uptrend", "", "1 when the close is above an upward weekly VStop (up for 3+ weeks) and the slow WEMA, on reasonable volume."),
        ("ta_rules", "TA Rules", "", "The weekly EMA flowchart on the last completed week: Maintain/Add, Momentum Fading, Be Cautious, Exit, Bullish Signal or Wait/Watch."),
        ("expert_take", "Expert Take", "", "Accumulate, Hold or Caution, decided in code from Stage Analysis and the TA Rules flowchart (Stage 2 is an Accumulate unless TA Rules warns); Pending without a Stage. expert_action says what to do with it: in Stage 2, Add from 1% below the 10W EMA to 4% above it, Wait for retracement further above, Wait for strength further below."),
        ("expert_action", "Expert Action", "", "Expert Take with what to do: Accumulate · Add (a Stage 2 stock from 1% below its 10W EMA to 4% above it, or a Stage 1 breakout), Accumulate · Wait for retracement (Stage 2, more than 4% above it), Accumulate · Wait for strength (Stage 2, more than 1% below it), Hold · Wait for breakout (Stage 1), Hold · Don't add (Stage 3), Caution or Pending."),
        ("conviction", "Conviction", "", "High, Medium or Low: how strongly Sentiment and the strength scans (or, without scans, weekly RS near the 52-week high) back the stock, less a point when the price is weak (weekly RS below -10 and more than 25% under the 52-week high). Shown beside Expert Take; never changes its verdict."),
        ("vstop_weekly", "VStop-W", "price", "Weekly volatility stop (ATR stop-and-reverse)."),
        ("vstop_weekly_direction", "VStop Dir", "", "Up or Down."),
        ("vstop_weekly_weeks_since_change", "VStop Weeks Ago", "", "Weeks since the weekly VStop last flipped."),
    ]),
    # Stage Analysis: uploaded weekly as a CSV in the dashboard's sidebar (stage_analysis.py), never
    # computed, so only screener tickers in the latest upload have it. The labels are stage_analysis.COLUMN_DEFS',
    # so the definitions come from the same glossary entries as the column tooltips.
    "stage": ("Stage Analysis (weekly upload)", [
        ("stage", "Stage", "", "Stage Analysis stage: S1 Accumulation, S2 Advancing, S3 Distribution, S4 Decline."),
        ("weeks_in_stage", "Stage Weeks", "", "Weeks the stock has been in its current stage, whichever stage it is, to the upload's latest closed week."),
        ("stage_mom", "Stage Mom", "", "The indicator's momentum phase: Accelerating, Recovering, Losing momentum or Declining."),
        ("cheat_entry", "CE", "", "Cheat Entry: Yes or No."),
        ("pead", "PEAD", "", "Post-earnings announcement drift: Strong / Moderate / Weak positive or negative (the export sometimes leaves the direction out); blank = none."),
        ("stage_vol", "Stage Vol", "", "The indicator's volume word: Explosive, Rising, Stable, Declining or Drying Up."),
        # The export's six columns of 2026-11-29 (owner: shown in the dashboard after Stage Vol AND published here).
        # India rows only: a US row has no scans and no count (blank, never 0); the four words may be blank.
        ("scans", "Scans", "", "The screening scans the stock passed in the export, as a list of names."),
        ("scan_count", "Scan Count", "", "How many of those scans it passed (0 = none; blank = not scanned, e.g. a US stock)."),
        ("strength_scans", "Strength Scans", "", "How many of its scans are relative-strength, breakout or volume screens -- what Conviction counts (blank when not scanned)."),
        ("curr_result", "Curr Result", "", "The latest quarter's results: Excellent, Strong, Average, Neutral, Weak, Poor or Pending."),
        ("curr_mgmt", "Curr Mgmt", "", "Management's tone on the latest quarter: Bullish, Optimistic, Neutral, Cautious, Bearish or Poor."),
        ("prev_result", "Prev Result", "", "The quarter before's results, on the same scale as Curr Result."),
        ("prev_mgmt", "Prev Mgmt", "", "Management's tone the quarter before, on the same scale as Curr Mgmt."),
        # The analyst-target columns of the 2026-12-08 export (owner, 2026-12-09: shown in the dashboard after Prev Mgmt AND
        # published here). Prices are in the stock's own currency; blank when no analyst covers it. Target Upside % is
        # worked out at the screener's own close (stage_analysis.live_target_upside), not copied from the export.
        ("target_avg", "Target Avg", "price", "The mean analyst price target, in the stock's own currency."),
        ("target_median", "Target Median", "price", "The median analyst price target."),
        ("target_min", "Target Min", "price", "The lowest analyst price target."),
        ("target_max", "Target Max", "price", "The highest analyst price target."),
        ("analysts", "Analysts", "", "How many analysts the targets come from."),
        ("target_upside", "Target Upside %", "%", "The mean target above (+) or below (-) the last close, in percent."),
        # The owner's own Wrap scans (2026-12-19), from the same weekly upload: the names matched and how many.
        ("wrap_scans", "Wrap Scans", "", "The owner's own Wrap scans the stock matched in the weekly upload, as a list of names (empty = checked, matched none)."),
        ("wrap_match_count", "Wrap Match Count", "", "How many of the Wrap scans it matched (0 = none; blank = not in an upload with Wrap scans)."),
        # The rest of the TheWrap export of 2026-12-19 (stage_analysis.py lists the headers they come from).
        ("wrap_extra_scans", "Wrap Extra Scans", "", "The export's further screens the stock is in (e.g. relative-strength leaders, institutional buying), as a list of names."),
        ("wrap_extra_count", "Wrap Extra Count", "", "How many of those further screens it is in."),
        ("wrap_warnings", "Wrap Warnings", "", "The export's warnings for the stock (e.g. a distribution warning, a guidance cut, a stage change this week), as a list."),
        ("wrap_warning_count", "Wrap Warning Count", "", "How many warnings it has (0 = none)."),
        ("wrap_s2_status", "S2 Status", "", "The Stage 2 run: Continues trend, Resumed, Re-entry or Removed (blank = not in a Stage 2 run)."),
        ("stage_weeks", "S2 Weeks", "", "Weeks the current Stage 2 run has lasted (blank outside Stage 2)."),
        ("wrap_s2_start", "S2 Start", "", "The week the current Stage 2 run began."),
        ("wrap_s2_return", "S2 Return %", "%", "The price return since the Stage 2 run began, in percent."),
        ("wrap_rs_rank", "Wrap RS Rank", "", "The export's relative-strength percentile, 0-100 (separate from the screener's own RS columns)."),
        ("wrap_rs_band", "Wrap RS Band", "", "That rank in words: Elite (90+), Strong, Above average, Below average, Weak, Very weak."),
        ("wrap_rs_trend", "Wrap RS Trend", "", "Where the export's RS is heading: Sustained rise, Rising, Falling, Sustained fall."),
        ("wrap_sector", "Sector", "", "The export's sector."),
        ("wrap_industry", "Industry", "", "The export's industry."),
        ("wrap_result_date", "Results Date", "", "The date of the latest (or next) quarterly results, as the export gave it."),
        ("wrap_delivery_pct", "Delivery %", "%", "Delivery volume as a share of traded volume (India only)."),
        ("wrap_asm", "ASM/ESM/GSM", "", "The exchange surveillance list and stage the stock is on, if any (India only)."),
        ("wrap_days_flagged", "Days Flagged", "", "Days the stock has been on that surveillance list."),
        ("wrap_board", "Board", "", "Main board or SME (India only)."),
        # Not a dashboard column (the Stage cell's hover shows it).
        ("stage_prev", "Previous Stage", "", "The stage it was in before the current one."),
        ("stage_uploaded", "Stage Uploaded", "", "When the CSV carrying these values was uploaded. Every value is the latest "
                                                  "full closed week as of then, so an older upload means older stages."),
    ]),
    # The owner's thesis (2026-12-20): hand-written in the dashboard (Ticker Notes panel or the Edit theses grid,
    # ticker_notes.json), blank until written. The one hand-written field published -- the owner chose to let
    # Claude chat read it; notes, flags, Interested and custom columns stay private.
    "thesis": ("Owner's thesis", [
        ("thesis", "Thesis", "text", "The owner's own investment thesis for the stock, written by hand; blank when "
                                     "none is written."),
    ]),
    "volume": ("Volume", [
        ("avg_volume_10d", "Vol 10D", "", "Average daily volume, last 10 sessions."),
        ("avg_volume_20d", "Vol 20D", "", "Average daily volume, last 20 sessions."),
        ("avg_volume_100d", "Vol 100D", "", "Average daily volume, last 100 sessions."),
        ("volume_trend", "Vol Trend", "", "Exploding / In-line / Declining: 10-day vs 100-day median volume."),
        ("net_volume_10d_dir", "Net Vol 10D", "", "Positive when more volume traded on up days than down days over 10 sessions."),
        ("net_volume_10d_ratio", "Net Vol 10D ratio", "%", "Net up-minus-down volume as a percent of the 10-day total."),
    ]),
    "range": ("Range and breakouts", [
        ("week52_high", "52W High", "price", "Trailing 52-week intraday high."),
        ("week52_low", "52W Low", "price", "Trailing 52-week intraday low."),
        ("week52_distance", "52WH Distance", "%", "Percent below the 52-week high (0 = at the high)."),
        ("week26_distance", "26WH Distance", "%", "Percent below the 26-week high."),
        ("week52_high_age", "52W High Age", "", "Sessions since the 52-week high was set."),
        ("high_5y", "5Y High", "price", "Highest intraday high in 5 years."),
        ("high_5y_distance", "5Y High Distance", "%", "Percent below the 5-year high."),
        ("breakout_window", "Breakout Window", "", "Sessions back to the level price is now testing (0 = nothing above, an all-time high)."),
        ("overhead_supply", "Overhead Supply", "%", "Share of the last year's volume traded above today's price."),
    ]),
    "valuation": ("Valuation", [
        ("trailing_pe", "P/E (TTM)", "x", "Trailing 12-month price to earnings (Yahoo Finance)."),
        ("forward_pe", "P/E (Fwd)", "x", "Forward price to earnings on analyst estimates (Yahoo Finance)."),
        ("pb_ratio", "P/B", "x", "Price to book (Yahoo Finance)."),
        ("ev_ebitda", "EV/EBITDA", "x", "Enterprise value to EBITDA (Yahoo Finance)."),
        ("p_cashflow", "P/Cashflow", "x", "Market cap / operating cash flow."),
        ("market_cap", "Market Cap", "money", "Shares outstanding x the last close, in the listing's currency as a "
                                              "plain number (rupees, not crore; dollars, not millions)."),
        ("shares_outstanding", "Shares Out", "", "Shares outstanding (Yahoo Finance)."),
    ]),
    "quality_growth": ("Quality and growth", [
        ("roe", "ROE %", "%", "Return on equity, TTM (Yahoo Finance)."),
        ("roce", "ROCE %", "%", "Return on capital employed, latest fiscal year."),
        ("cfo_op_5yr", "CFO/OP 5Y", "x", "Operating cash flow / operating income over up to 5 years (above 1 = good cash conversion)."),
        ("qtr_profit_growth", "Qtr Profit Growth %", "%", "Latest quarter's net income vs the same quarter a year ago."),
        ("qtr_eps_growth", "Qtr EPS Growth %", "%", "Latest quarter's diluted EPS vs the same quarter a year ago (lower than "
                                                    "profit growth = dilution). When Yahoo has no comparable year-ago EPS "
                                                    "(EPS Growth basis 'profit'), this is the profit growth instead and "
                                                    "says nothing about dilution."),
        ("qtr_eps_growth_basis", "EPS Growth basis", "", "'eps': Qtr EPS Growth % is diluted EPS against the same quarter a "
                                                         "year ago. 'profit': that quarter is missing from Yahoo's statements "
                                                         "or the share count jumped (an unadjusted bonus or split), so it "
                                                         "shows Qtr Profit Growth % instead."),
        ("qtr_revenue_growth", "Qtr Revenue Growth %", "%", "Latest quarter's revenue vs a year ago."),
        ("reported_qtr", "Reported Qtr", "", "The quarter those growth figures are for."),
    ]),
    # Not row fields: the dashboard's own hover text for each signal (glossary.py), computed by
    # explanations() when a record is built, so another app can say WHY a signal reads as it does.
    "explain": ("Why the signals read as they do", [
        ("trend_why", "Trend: why", "", "Each condition behind Trend -- passed (✓), failed (✗) or too close to call (–) -- with the numbers, then the test for Strong."),
        ("tech_uptrend_why", "Tech Uptrend: why", "", "Each requirement of Tech Uptrend, passed or failed, with the numbers."),
        ("ta_rules_why", "TA Rules: why", "", "The path taken through the weekly EMA flowchart on the last completed week, with the numbers each step was decided on."),
        ("volume_trend_why", "Vol Trend: why", "", "The 10-day vs 100-day median volume ratio against the Exploding and Declining thresholds."),
        ("expert_take_why", "Expert Take: why", "", "What decided the Expert Take verdict (Stage, TA Rules, weekly RS, the 52-week high and the 10W EMA distance; Stage Mom in S1), the context it did not count (Sentiment, Conviction, CE, PEAD), and any news FYI (news never changes the verdict)."),
    ]),
}
# Catalog fields whose glossary entry (glossary.column_definitions, keyed by column label) is under
# another label than the metric's.
GLOSSARY_LABELS = {"last_close": "Last"}

# The screener's AI write-ups, from expert_views.json and fundamentals.json. Published for the
# screener's own tickers only (the library-only ones have no write-up).
AI_EXPERT_FIELDS = ("headline", "technical_summary", "catalyst_summary", "actionable_take", "verdict", "as_of")
AI_SENTIMENT_FIELDS = ("sentiment", "sentiment_drivers", "sentiment_basis", "sentiment_trend", "sentiment_not_counted", "reasoning_note", "ai_rule_sentiment", "reasoning", "earnings_summary", "future_guidance",
                       "outlook_tone", "outlook_quote", "guidance_change", "analyst_action", "analyst_firm",
                       "profit_yoy_pct", "revenue_yoy_pct", "results_vs_estimate", "earnings_report_date", "as_of")
AI_GROUP = "ai_views"

PUBLIC_FIELDS = tuple(f for _, fields in METRIC_GROUPS.values() for f, *_ in fields)
GROUP_NAMES = tuple(METRIC_GROUPS) + (AI_GROUP,)


def catalog(settings=None):
    """[{field, group, label, unit, description, ord}] -- the menu a model picks from, with the
    moving-average periods taken from the screener's settings. A metric's description is the
    dashboard's own glossary entry (the column's header tooltip) where it has one, so a number
    means the same thing here as on screen; the short text in METRIC_GROUPS covers the rest."""
    import glossary
    settings = settings or stock_data.load_settings()
    w_fast, w_mid, w_slow = settings["ema_weekly"]
    d_fast, d_mid, d_slow = settings["ema_daily"]
    names = {"w_fast": w_fast, "w_mid": w_mid, "w_slow": w_slow, "d_fast": d_fast, "d_mid": d_mid, "d_slow": d_slow}
    defs = glossary.column_definitions(settings, glossary.ema_col_labels(settings))
    out = []
    for group, (_, fields) in METRIC_GROUPS.items():
        for field, label, unit, description in fields:
            label = label.format(**names)
            out.append({"field": field, "group": group, "label": label, "unit": unit,
                        "description": defs.get(GLOSSARY_LABELS.get(field, label)) or description, "ord": len(out)})
    out.append({"field": AI_GROUP, "group": AI_GROUP, "label": "Expert Take and Sentiment write-ups", "unit": "",
                "description": "The screener's nightly AI write-ups: Expert Take (headline, technical and catalyst "
                               "summaries, trade plan; write_up_verdict is the verdict when it was written -- the "
                               "current one is expert_take, and verdict_note says when they differ) and Sentiment "
                               "(earnings, guidance, outlook, analyst actions). "
                               "Sentiment's label is sentiment, decided as sentiment_basis and sentiment_drivers say; "
                               "its reasoning is the AI rule's own case, and when that rule reached another label "
                               "(ai_rule_sentiment) reasoning_note says so -- report the label, not the reasoning's "
                               "verdict. sentiment_not_counted lists news and broker changes left out of the label and "
                               "why (first announced earlier, or not confirmed): the write-ups were written before that "
                               "was checked and may still tell them as new. Screener tickers only.", "ord": len(out)})
    return out


def listing_of(ticker):
    """(exchange, currency) from the ticker's suffix: .NS NSE, .BO BSE, otherwise a US listing."""
    t = (ticker or "").upper()
    if t.endswith(".NS"):
        return "NSE", "INR"
    if t.endswith(".BO"):
        return "BSE", "INR"
    return "US", "USD"


def _clean(value):
    """JSON-safe: NaN/inf become None, numpy scalars plain Python, floats rounded."""
    if hasattr(value, "item") and not isinstance(value, (list, dict, str)):
        try:
            value = value.item()
        except (ValueError, AttributeError):
            pass
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return None
        return round(value, 4)
    return value


def public_metrics(row):
    """{field: value} for the catalog's fields only."""
    return {f: _clean(row.get(f)) for f in PUBLIC_FIELDS if f in row}


def expert_write_up(expert, live_verdict):
    """The published Expert Take write-up with its verdict under write_up_verdict and, when the live
    Expert Take (expert_take, decided from the columns on every run) is another, verdict_note saying so.

    Owner, 2026-12-18: the write-up's verdict is the one decided when the nightly job wrote it, and it
    was published as "verdict" -- on that day 8 of 146 published write-ups carried a verdict the live
    column no longer had (one stock had since lost its Stage), and a reader takes a field called
    verdict as the current one. A copy; also reads a block stored before then (verdict under "verdict")."""
    if not isinstance(expert, dict) or not expert:
        return expert
    out = {k: v for k, v in expert.items() if k not in ("verdict", "verdict_note")}
    own = expert.get("write_up_verdict") or expert.get("verdict")
    if own:
        out["write_up_verdict"] = own
        live = str(live_verdict or "").strip()
        if live and live.upper() != str(own).strip().upper():
            out["verdict_note"] = (f"The write-up was written when Expert Take was {str(own).strip().title()} "
                                   f"({expert.get('as_of') or 'undated'}); Expert Take is {live} now (expert_take, "
                                   f"decided live from Stage and TA Rules) -- report {live}, and read the write-up "
                                   f"as of its date.")
    return out


def ai_views(expert_view, fundamental, live_verdict=None):
    """{"expert": {...}, "sentiment": {...}} from the two write-up files, only the listed fields,
    or {} when the ticker has neither. `live_verdict` is the row's expert_take (expert_write_up)."""
    from expert_views import _is_valid_view
    from fundamentals_eval import counted_analyst
    out = {}
    if isinstance(expert_view, dict) and expert_view:
        if _is_valid_view(expert_view):
            out["expert"] = expert_write_up(
                {f: expert_view.get(f) for f in AI_EXPERT_FIELDS if expert_view.get(f) not in (None, "")},
                live_verdict)
        else:
            # A pending or failed placeholder (expert_views.stale_view_fallback): its HOLD fills a field, it
            # is not a verdict, and its summaries are boilerplate. Its headline says why there is no
            # write-up ("Analysis pending -- ..."), and keeps a live lookup from putting the stored,
            # older write-up back (market_lookup.lookup refills only an empty ai block).
            out["expert"] = {f: expert_view.get(f) for f in ("headline", "as_of") if expert_view.get(f)}
    if isinstance(fundamental, dict) and fundamental:
        # A broker change nobody confirmed (news_confirm) is not published as one.
        unsure = () if counted_analyst(fundamental)[0] else ("analyst_action", "analyst_firm")
        out["sentiment"] = {f: fundamental.get(f) for f in AI_SENTIMENT_FIELDS
                            if fundamental.get(f) not in (None, "") and f not in unsure}
    return {k: v for k, v in out.items() if v}


def explanations(row, settings=None, expert_view=None):
    """{field: text} for the explain group: the dashboard's hover text for Trend, Tech Uptrend, TA Rules
    and Vol Trend (glossary.py -- the same words as on screen), and what decided Expert Take
    (expert_views.expert_take_for_row: its reasons, and the news step when it lowered the verdict)."""
    import glossary
    from expert_views import expert_take_for_row
    settings = settings or stock_data.load_settings()
    labels = glossary.ema_col_labels(settings)
    out = {}
    if "trend" in row:
        out["trend_why"] = glossary.trend_tooltip(row, labels)
    if "tech_uptrend" in row:
        out["tech_uptrend_why"] = glossary.tech_uptrend_tooltip(row, settings, labels)
    if "ta_rules" in row:
        out["ta_rules_why"] = glossary.ta_rules_tooltip(row)
    if "volume_trend" in row:
        out["volume_trend_why"] = glossary.vol_trend_tooltip(row, settings)
    if row.get("trend") or row.get("stage"):
        take = expert_take_for_row(row, expert_view or {})
        why = f"{take['label']}: " + "; ".join(take["reasons"])
        risk = take.get("news_risk") or {}
        if take.get("news_noted"):
            why += (". News FYI (does not change the verdict): "
                    f"{risk.get('category') or 'a material negative event'} ({risk.get('date') or 'undated'})"
                    + (f' - "{risk["quote"]}"' if risk.get("quote") else ""))
        out["expert_take_why"] = why
    return out


def public_record(row, source, expert_view=None, fundamental=None, as_of=None, settings=None):
    """The record another app gets for one row: identity, provenance, metrics (with the explain
    group) and AI views."""
    ticker = row.get("ticker")
    exchange, currency = listing_of(ticker)
    return {"ticker": ticker, "company_name": row.get("company_name") or ticker, "exchange": exchange,
            "currency": currency, "source": source, "data_end": row.get("data_end"),
            "as_of": as_of or datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "metrics": public_metrics(row) | explanations(row, settings, expert_view),
            "ai": ai_views(expert_view, fundamental, row.get("expert_take"))}


# A group that always comes with another: a caller asking for the technical picture names "trend" and
# leaves "stage" out (Claude chat did, 2026-10-25: "technical data" got every signal but Stage
# Analysis), so trend brings stage along. A stock outside the weekly upload just has no stage block.
# The owner's thesis (2026-12-20) comes along with trend and with stage: a question about a stock's setup gets the
# owner's own case for it too.
COMPANION_GROUPS = {"trend": ("stage", "thesis"), "stage": ("thesis",)}


def with_companions(groups):
    """groups with each COMPANION_GROUPS follower added right after its leader, order kept, no repeats."""
    out = []
    for g in groups:
        for x in (g,) + tuple(COMPANION_GROUPS.get(g, ())):
            if x not in out:
                out.append(x)
    return out


def select_groups(record, groups=None):
    """The record with only the asked groups' metrics: {group: {label: value}}, plus ai_views when
    asked. Unknown group names are ignored; none asked means every group; trend brings stage
    (COMPANION_GROUPS)."""
    wanted = with_companions([g for g in (groups or GROUP_NAMES) if g in GROUP_NAMES]) or list(GROUP_NAMES)
    metrics = record.get("metrics") or {}
    out = {}
    for group in wanted:
        if group == AI_GROUP:
            if record.get("ai"):
                out[AI_GROUP] = record["ai"]
            continue
        values = {f: metrics.get(f) for f, *_ in METRIC_GROUPS[group][1] if metrics.get(f) is not None}
        if values:
            out[group] = values
    return out


def benchmark_for(ticker, ticker_index=None):
    """The benchmark RS and relative returns are measured against: the ticker's recorded index
    when the screener knows it, else Nifty 500 for an Indian listing and the S&P 500 otherwise --
    what detect_ticker_index would decide, without its Yahoo lookup.

    ticker_index is load_ticker_index()'s {ticker: {"index", "benchmark"}}. The first library run
    crashed (TypeError) because this read each entry as a bare index name."""
    entry = (ticker_index or {}).get(ticker)
    index_name = entry.get("index") if isinstance(entry, dict) else entry
    if isinstance(index_name, str) and index_name in stock_data.INDEX_DEFINITIONS:
        return index_name, stock_data.INDEX_DEFINITIONS[index_name]
    name = "Nifty 500" if listing_of(ticker)[1] == "INR" else "S&P 500"
    return name, stock_data.INDEX_DEFINITIONS[name]


# A ticker missing from a bulk download is asked for once more, after this pause. Yahoo leaves single
# symbols out of a batch now and then (a rate-limited or slow symbol: on Vercel, an NSE ticker came back
# empty while the S&P one beside it, the same minute, was complete), and fetch_snapshot skips an empty
# ticker without a word.
RETRY_MISSING_WAIT_S = 3


def compute_rows(tickers, settings=None, ticker_index=None, retry_wait=RETRY_MISSING_WAIT_S):
    """{ticker: row} computed live by fetch_snapshot, one call per benchmark (it cannot mix
    benchmarks in one call). A ticker Yahoo returned nothing for is tried once more (retry_wait
    seconds later, None = no retry), then simply absent; a benchmark group whose download fails
    raises, as fetch_snapshot does."""
    settings = settings or stock_data.load_settings()
    wanted = list(dict.fromkeys(t.strip().upper() for t in tickers if t and t.strip()))
    rows = _compute_once(wanted, settings, ticker_index)
    missing = [t for t in wanted if t not in rows]
    if missing and retry_wait is not None:
        time.sleep(retry_wait)
        rows.update(_compute_once(missing, settings, ticker_index))
    return rows


def _compute_once(tickers, settings, ticker_index):
    groups = {}
    for t in tickers:
        groups.setdefault(benchmark_for(t, ticker_index), []).append(t)
    # Expert Take as the dashboard decides it, for a row with no nightly write-up (no news FYI to attach). A row with no
    # Stage Analysis -- every library-only ticker, since the weekly upload covers the watchlists only -- is Pending.
    from expert_views import attach_expert_take
    rows = {}
    for (index_name, benchmark), members in groups.items():
        results, _as_of = stock_data.fetch_snapshot(members, benchmark=benchmark, settings=settings)
        for row in results:
            row.setdefault("index_name", index_name)
            attach_expert_take(row, {})
            rows[row["ticker"]] = row
    return rows
