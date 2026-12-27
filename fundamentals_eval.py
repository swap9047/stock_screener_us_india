import calendar
import math
import os
import re
from datetime import date, datetime, timedelta, timezone
from google.genai import types

import llm_util
import model_settings
import news_confirm
import yfinance as yf

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
FUNDAMENTALS_FILE = os.path.join(SCRIPT_DIR, "fundamentals.json")

# How far back the grounded news search looks, per market. Equal today, but kept
# as two knobs resolved off the TICKER SUFFIX rather than one constant: India
# reports with a longer lag than the US (~30-45 days post quarter-end vs ~2-3
# weeks), so these have differed before and may again.
#
# The suffix, not the market key. This used to be a dict keyed by markets.json
# keys with an unrecognized key falling back to the US window -- the same shape
# as the old get_exchange_label bug (see stock_data.py), and it failed the same
# way: watchlists are user-creatable from the dashboard, so every new one
# silently got the US number. That is not hypothetical -- a user-created
# watchlist was added with 11 .NS/.BO tickers and a ^CRSLDX benchmark, and every
# one of them was searched with the US window instead of India's.
#
# 50 days for both, and deliberately the same number today. US sat at 25 against a
# ~91-day reporting cycle, so for most of a quarter a US ticker had no earnings
# news in range at all and Sentiment fell back to whatever analyst or guidance
# item happened to land: on 2026-09-17, 18 of the 24 Unknown views were tickers
# whose last report was 35-66 days old -- outside the window, so the search
# correctly reported nothing and the guard correctly refused a verdict. 50 keeps
# the last report in range for most of the cycle in both markets.
#
# Two knock-on effects, both wanted. _check_quarter_freshness only judges a
# cited date when the real report is INSIDE the window, so it now actually runs
# for US reports 25-50 days old instead of failing open. And needs_targeted_retry
# fires on an anchor inside the window, so a Neutral/Unknown US view whose report
# is 30 days old now earns the narrow second search for the exact figures --
# which costs calls, and is the point.
INDIA_SEARCH_WINDOW_DAYS = 50
US_SEARCH_WINDOW_DAYS = 50


def search_window_days(market=None, ticker=None):
    """News-search lookback for a ticker, in days. `market` is accepted only
    so old single-argument call sites keep working; the suffix wins."""
    if ticker and (ticker.endswith(".NS") or ticker.endswith(".BO")):
        return INDIA_SEARCH_WINDOW_DAYS
    if ticker:
        return US_SEARCH_WINDOW_DAYS
    return INDIA_SEARCH_WINDOW_DAYS if market == "india_invested" else US_SEARCH_WINDOW_DAYS


# The window above is the FLOOR. A fixed 50 days still loses each quarter's
# results for the second half of the quarter: companies report every ~91 days,
# so on 2026-10-02 31 of 44 US and all 47 India tickers with a known report
# date had last reported 51-81 days earlier. Those results were still the
# latest, but out of range, so Sentiment fell to "Neutral, no evidence" until
# the next season -- Positives went 67 -> 33 in a week and Red flags 17 -> 27,
# and it would repeat every quarter. So the window now reaches back to the
# company's own last report (Yahoo's confirmed date), with a few days' lead for
# the pre-results run-up.
ANCHOR_LEAD_DAYS = 7
# A report older than this is not "the current quarter" any more (overdue
# filer, or Yahoo returning an ancient date -- one India ticker carried an
# 8-year-old one), so it is not used as an anchor.
MAX_ANCHOR_AGE_DAYS = 120
MAX_SEARCH_WINDOW_DAYS = 120
# No usable date (27 of 74 India tickers had none): a full quarter plus the
# usual reporting lag, so the last report is still very likely in range.
FALLBACK_SEARCH_WINDOW_DAYS = 100


def search_window_for(ticker, last_report=None, market=None, today=None):
    """Days of news the Sentiment search covers for this ticker: back to its
    last confirmed results (`last_report`, a date) minus ANCHOR_LEAD_DAYS,
    never less than search_window_days() and never more than
    MAX_SEARCH_WINDOW_DAYS; FALLBACK_SEARCH_WINDOW_DAYS when there is no
    plausible report date."""
    floor = search_window_days(market, ticker)
    today = today or datetime.now(timezone.utc).date()
    if last_report is not None:
        age = (today - last_report).days
        if 0 <= age <= MAX_ANCHOR_AGE_DAYS:
            return min(max(floor, age + ANCHOR_LEAD_DAYS), MAX_SEARCH_WINDOW_DAYS)
    return max(floor, FALLBACK_SEARCH_WINDOW_DAYS)


# How far back a cited earnings date may sit and still belong to the SAME
# reporting period. Deliberately separate from the search window above: one is
# "how far back do we look for news", the other is "is this the current
# quarter". _check_quarter_freshness used to reuse the search window for both.
QUARTER_SPAN_DAYS = 92

# Shared with news_summary and expert_views -- see llm_util.
_generate_with_timeout = llm_util.generate_with_timeout


def _clean_json_text(text):
    """Strip markdown code blocks from model JSON output."""
    t = (text or "").strip()
    if t.startswith("```json"):
        t = t[7:]
    elif t.startswith("```"):
        t = t[3:]
    if t.endswith("```"):
        t = t[:-3]
    return t.strip()

# The grounded-search ladder for this pipeline's news stage, and the source
# label written to the view for whichever rung answered.
SEARCH_MODEL = "models/gemma-4-26b-a4b-it"
SEARCH_SOURCE_LABELS = {SEARCH_MODEL: "🔍 Gemma-4-26B (Google Search)"}
# There is no fallback MODEL any more, deliberately. This used to end on
# models/gemma-4-31b-it, which answered 0 of ~63 calls across four runs on
# 2026-09-17/18 (overwhelmingly 500 INTERNAL) while 26b answered ~83% -- a second
# Gemma on the same backend was never an independent failure domain. The ladder is
# three attempts on SEARCH_MODEL instead, each on a different API key
# (llm_util.same_model_tiers + RotatingGeminiClient._pick's `avoid`).

# Last resort for the REASONING stage, after the configured model and its retry.
# 26b, matching news_summary.REASONING_FALLBACK_MODEL -- both reasoning ladders
# here used to end on gemma-4-31b-it with nothing behind them, so a double
# failure of gemini-3.5-flash-lite landed on the model that answered 0 of 40
# calls on 2026-09-17 while 26b answered ~83%. A last rung that does not answer
# is the same as having no last rung.
REASONING_FALLBACK_MODEL = "models/gemma-4-26b-a4b-it"


def fetch_fundamental_news(client, ticker, market, company_name, is_retry=False, window_days=None):
    """Grounded search for the current quarter's numbers: three attempts on
    SEARCH_MODEL, each on a different API key (llm_util.same_model_tiers).

    Was a hand-rolled 26b-then-31b loop with no same-model retry, so one
    transient 429/503 demoted the search to a model that turned out never to
    answer -- see the note above the constants. On exhaustion it raises
    TimeoutError for the caller's retry queue; on the retry pass it settles for
    "no news" instead."""
    from stock_data import get_exchange_label

    as_of_date = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    window = window_days or search_window_days(market, ticker)
    cutoff_date = (datetime.now(timezone.utc) - timedelta(days=window)).strftime("%Y-%m-%d")
    exchange = get_exchange_label(market, ticker)
    
    bare = ticker.rsplit(".", 1)[0] if ticker.endswith(".NS") or ticker.endswith(".BO") else ticker
    name = f"{company_name} ({bare})" if company_name and company_name != ticker else bare

    prompt = (
        f"Search for the MOST RECENT quarterly earnings release (current quarter only, ignore older quarters), "
        f"forward guidance, and recent analyst coverage/ratings for {exchange} stock {name} "
        f"between {cutoff_date} and {as_of_date}. "
        "Extract hard numbers (EPS, Revenue, Guidance) and explicit analyst upgrades/downgrades. "
        # Indian results are usually reported as absolute PAT/revenue in crores;
        # without the year-ago figure there is no direction to judge -- and most
        # smaller companies have no consensus estimate to beat or miss.
        "For the results, give the year-ago quarter's figures or the year-on-year % change for "
        "revenue and for EPS (or net profit/PAT if EPS is not reported), and say whether they beat "
        "or missed analyst estimates if estimates were published. "
        # US guidance is usually a number ("Q3 revenue $54B"), not "raised" or
        # "lowered"; what it says is how it sits against the Street. Asked for
        # as the news reports it -- the reasoning stage must not compute it.
        "If the company issued guidance, say how it compares with analysts' consensus (above, below "
        "or in line), as the news reports it, with the consensus figure and the date. "
        # Most companies (India especially) give no formal guidance, and on
        # 2026-09-26 only 12 of 124 views recorded a guidance change. Ask for
        # what management DID say about the coming quarters, in its own words,
        # so the reasoning stage can read an outlook tone (see rule 8 there).
        "If the company gives no formal guidance, report management's own stated outlook for the "
        "coming quarters (demand, margins, orders), quoting their words and the date. "
        # The window is 50 days and can hold a report plus later guidance and
        # several analyst notes, so say which one wins rather than leaving the
        # ordering to the model: NEWEST FIRST, each dated, latest wins a conflict.
        "List what you find NEWEST FIRST, and give the exact date of each item. "
        "If two items disagree, the more recent one is the answer. "
        "Be extremely concise. If there is no material news, output nothing."
    )
    
    from stock_data import load_settings
    settings = load_settings()
    # Per model (2026-11-22): a Gemini backup in F1's chain gets a small thinking budget, Gemma none.
    search_budget = model_settings.search_budget("F1", settings)
    resp, used = llm_util.run_model_ladder(
        client, prompt, model_settings.tiers("F1", settings),
        lambda m: model_settings.search_config(m, search_budget), label="fundamental-search", subject=ticker,
        timeout=llm_util.SEARCH_TIMEOUT_SECONDS,
        # Tool-call text is a failed try; "nothing" without a search gets one more try (owner, 2026-11-15).
        on_success=llm_util.SearchReplyCheck(),
    )
    if used is not None:
        text = "" if llm_util.unsearched_nothing(resp) else (resp.text or "").strip()
        return (text or "No recent fundamental news found."), SEARCH_SOURCE_LABELS.get(used) or model_settings.search_source_label(used)
    if not is_retry:
        raise TimeoutError("Search timed out. Add to retry queue.")
    return "No recent fundamental news found.", "⚪ No Source"

def _atomic_write_json(path, data):
    """Delegates to stock_data.atomic_write_json -- this used to be a private
    copy in each of the three store modules."""
    from stock_data import atomic_write_json
    atomic_write_json(path, data)


def load_fundamentals():
    """The stored AI fundamental views, keyed by ticker.

    Raises json_store.DataFileError when the file EXISTS but will not parse; a
    missing file is still {} (nothing has been generated yet, which is normal).

    It used to swallow every exception and return {}. The refresh loops do
    `store = load_*(); store[tk] = view; save_*(store)`, so one unreadable byte
    turned into a store containing only the tickers that run happened to reach --
    and commit-data pushed that to the data repo. Loud beats a silent wipe of
    work that costs hours of API time to regenerate.
    """
    from json_store import read_json_strict
    return read_json_strict(FUNDAMENTALS_FILE, {})

def save_fundamentals(data):
    _atomic_write_json(FUNDAMENTALS_FILE, data)

# A view older than this shows as Unknown (STALE). 5, not 4, since 2026-11-26: Sentiment's full runs are
# Tuesday and Friday 21:00 ET (refresh_fundamentals.FULL_RUN_WEEKDAYS), so a view is up to ~4 days old when the
# next full run replaces it, and a top-up night retries the stocks a full run missed.
SENTIMENT_STALE_DAYS = 5

def normalize_view(data):
    """Tidy the model's sentiment before it is validated: "POSITIVE " is the
    same answer as "Positive". _is_valid_view matches the four labels exactly,
    so a case or whitespace slip used to discard a complete analysis. Anything
    that is not a dict is returned untouched -- the ladder rejects that shape
    (llm_util.json_object)."""
    if isinstance(data, dict) and isinstance(data.get("sentiment"), str):
        data["sentiment"] = data["sentiment"].strip().capitalize()
    if isinstance(data, dict):
        _normalize_outlook(data)
        _normalize_consensus(data)
        _normalize_analyst(data)
        _normalize_results(data)
    return data


OUTLOOK_TONES = ("improving", "steady", "cautious")


def _normalize_outlook(data):
    """Keep an outlook tone only if it is one of OUTLOOK_TONES AND carries
    management's words in outlook_quote. A tone with no quote is the model's
    own impression, not something management said -- exactly the soft,
    upbeat-press-release reading rule 8 exists to keep out. Always leaves both
    keys present (None when absent)."""
    tone = data.get("outlook_tone")
    tone = tone.strip().lower() if isinstance(tone, str) else None
    quote = data.get("outlook_quote")
    quote = quote.strip() if isinstance(quote, str) else None
    if tone not in OUTLOOK_TONES or not quote or _field_is_placeholder(quote):
        tone, quote = None, None
    data["outlook_tone"], data["outlook_quote"] = tone, quote
    return data


CONSENSUS_COMPARISONS = ("above", "below", "inline")


def _normalize_consensus(data):
    """Guidance vs consensus (rule 11): "above"/"below"/"inline", kept only
    with the news's own comparison in guidance_consensus_quote -- the same
    guard as the outlook. A comparison the model worked out itself (against a
    consensus it may have half-remembered) is exactly what must not decide a
    label. Always leaves both keys present (None when absent)."""
    c = data.get("guidance_vs_consensus")
    c = c.strip().lower().replace("-", "").replace(" ", "") if isinstance(c, str) else None
    quote = data.get("guidance_consensus_quote")
    quote = quote.strip() if isinstance(quote, str) else None
    if c not in CONSENSUS_COMPARISONS or not quote or _field_is_placeholder(quote):
        c, quote = None, None
    data["guidance_vs_consensus"], data["guidance_consensus_quote"] = c, quote
    return data


# Rating sources that are an algorithm or a website, not an analyst (rule 9).
# Matched as lower-case substrings of analyst_firm. Found live on 2026-09-26: a
# StockInvest.us "upgrade" turned a Negative view Positive, and a MarketsMojo
# "Buy" was cited as analyst support.
NON_ANALYST_SOURCES = (
    # "zacks", not "zacks rank": its quant rank also arrives as "Zacks Research"
    # (found in the 2026-10-03 A/B, credited as an upgrade).
    "stockinvest", "marketsmojo", "mojo", "zacks", "tipranks", "smart score",
    "simply wall", "trendlyne", "tickertape", "seeking alpha", "wallstreetzen",
    "stockopedia", "gurufocus", "macroaxis", "danelfin", "weiss", "investing.com",
)


def analyst_change(view):
    """(action, firm) of a view's upgrade or downgrade by a named firm that is not an algorithmic rating source
    (rule 9), confirmed or not; (None, None) when it has none."""
    action, firm = ((view or {}).get(k) for k in ("analyst_action", "analyst_firm"))
    action = action.strip().lower() if isinstance(action, str) else None
    firm = firm.strip() if isinstance(firm, str) else None
    if (action not in ("upgrade", "downgrade") or not firm or _field_is_placeholder(firm)
            or any(src in firm.lower() for src in NON_ANALYST_SOURCES)):
        return None, None
    return action, firm


def counted_analyst(view):
    """analyst_change once the second question has confirmed it (news_confirm, owner 2026-12-27), else (None, None).
    Everything that counts, shows or publishes a broker change reads it here: a raised price target had been recorded
    as an upgrade, and a website author as a broker."""
    return analyst_change(view) if (view or {}).get("analyst_check") == "confirmed" else (None, None)


def _normalize_analyst(data):
    """Keep analyst_action only when analyst_change does. Always leaves both keys present, and never the model's own
    word that it is confirmed."""
    data["analyst_action"], data["analyst_firm"] = analyst_change(data)
    data.pop("analyst_check", None)
    return data


# A profit change outside this range is not a reading (a model slip, or a
# percent written as a ratio); a swing to a loss legitimately goes below -100.
_PROFIT_YOY_RANGE = (-1000.0, 2000.0)


def _parse_pct(value):
    """A percentage the model wrote as 22.5, "22.5%", "+22.5 %" -> 22.5;
    anything else (N/A, prose, a bool, an implausible size) -> None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        x = float(value)
    elif isinstance(value, str):
        m = re.fullmatch(r"\s*([+-]?\d+(?:\.\d+)?)\s*%?\s*", value)
        if not m:
            return None
        x = float(m.group(1))
    else:
        return None
    lo, hi = _PROFIT_YOY_RANGE
    return round(x, 1) if math.isfinite(x) and lo <= x <= hi else None


def _normalize_results(data):
    """Tidy the results fields (rule 10): profit_yoy_pct and revenue_yoy_pct to
    a number or None, results_vs_estimate to beat/miss/inline or None,
    profit_metric to EPS/PAT or None. Leaves every key present."""
    data["profit_yoy_pct"] = _parse_pct(data.get("profit_yoy_pct"))
    data["revenue_yoy_pct"] = _parse_pct(data.get("revenue_yoy_pct"))
    r = data.get("results_vs_estimate")
    r = r.strip().lower().replace("-", "").replace(" ", "") if isinstance(r, str) else ""
    data["results_vs_estimate"] = ("beat" if r.startswith("beat") else "miss" if r.startswith("miss")
                                   else "inline" if r in ("inline", "met") else None)
    m = data.get("profit_metric")
    m = m.strip().upper() if isinstance(m, str) else ""
    data["profit_metric"] = "EPS" if m == "EPS" else ("PAT" if m in ("PAT", "NET PROFIT", "NET INCOME") else None)
    return data


# --- The verdict: decided in code, weighted toward forward-looking signals ---------
#
# The owner's rule (2026-10-03): the quarter just reported cannot say where a
# company is going, so what looks ahead carries the weight, and the quarter only
# adds a little --
#
#   guidance raised / lowered            +-15 outweighs everything else together (14)
#   management's quoted outlook          +-6  improving / cautious (needs the quote)
#   guidance above / below consensus     +-3  only as the news states it, quoted
#   named-firm analyst action            +-3  upgrade / downgrade
#   profit (EPS, else PAT) YoY change    +-1  only beyond the threshold, strictly
#   beat / miss of a STATED consensus    +-1
#
# Weights are the owner's (2026-10-03). Guidance went 9 -> 15 when the outlook
# went 3 -> 6: at 9, lowered guidance against an improving outlook plus an
# upgrade (6 + 3) tied, and the quarter then decided -- breaking "guidance
# outweighs everything". Raised guidance still below consensus is therefore
# Positive, as the owner ruled. The outlook outweighs one analyst action or
# consensus comparison, but not both together.
#
# Positive needs a positive total AND at least one forward signal pointing up;
# Negative the mirror. So the quarter cannot outvote management (strong growth +
# a beat + a cautious outlook = Negative), but does break a tie between forward
# signals (improving outlook vs a downgrade). With NO directional forward signal
# -- none found, or only a steady outlook / maintained guidance -- the quarter
# decides on its own, at higher bars: profit up more than 25% is Positive, down
# more than 20% Negative (owner's rule, same day). A beat or miss alone never
# decides. Sales growth is extracted and shown to Expert Take but is not a signal. One caveat to
# keep watching: management commentary reads "improving" about 4x as often as
# "cautious", so outlook-led Positives are the label most exposed to an upbeat
# press release -- requiring management's own quoted words is the guard.
PROFIT_YOY_THRESHOLD_PCT = 15.0
PROFIT_ALONE_UP_PCT, PROFIT_ALONE_DOWN_PCT = 25.0, 20.0
_GUIDANCE_POINTS, _OUTLOOK_POINTS, _CONSENSUS_POINTS, _ANALYST_POINTS, _QUARTER_POINTS = 15, 6, 3, 3, 1


def score_sentiment(view, threshold=PROFIT_YOY_THRESHOLD_PCT,
                    alone_up=PROFIT_ALONE_UP_PCT, alone_down=PROFIT_ALONE_DOWN_PCT):
    """(sentiment, drivers) from a view's extracted facts -- see above. Drivers
    list the forward signals first, then the quarter's."""
    v = view or {}
    points, forward, drivers = 0, set(), []

    def add(n, text, is_forward):
        nonlocal points
        points += n
        if is_forward:
            forward.add(1 if n > 0 else -1)
        drivers.append(text)

    guidance = (v.get("guidance_change") or "").strip().lower()
    if guidance == "raised":
        add(_GUIDANCE_POINTS, "Guidance raised", True)
    elif guidance == "lowered":
        add(-_GUIDANCE_POINTS, "Guidance lowered", True)
    cons = (v.get("guidance_vs_consensus") or "").strip().lower() if v.get("guidance_consensus_quote") else ""
    if cons == "above":
        add(_CONSENSUS_POINTS, "Guidance above consensus", True)
    elif cons == "below":
        add(-_CONSENSUS_POINTS, "Guidance below consensus", True)
    tone = (v.get("outlook_tone") or "").strip().lower() if v.get("outlook_quote") else ""
    if tone == "improving":
        add(_OUTLOOK_POINTS, "Outlook improving", True)
    elif tone == "cautious":
        add(-_OUTLOOK_POINTS, "Outlook cautious", True)
    action, firm = counted_analyst(v)
    if action:
        add(_ANALYST_POINTS if action == "upgrade" else -_ANALYST_POINTS, f"{action.title()} by {firm}", True)

    results = v.get("results_vs_estimate")
    if results == "beat":
        add(_QUARTER_POINTS, "Beat consensus estimates", False)
    elif results == "miss":
        add(-_QUARTER_POINTS, "Missed consensus estimates", False)

    def _num(key):
        x = v.get(key)
        return x if isinstance(x, (int, float)) and not isinstance(x, bool) else None

    yoy = _num("profit_yoy_pct")
    metric = v.get("profit_metric") or "Profit"
    if yoy is not None and yoy > threshold:
        add(_QUARTER_POINTS, f"{metric} {yoy:+.0f}% YoY", False)
    elif yoy is not None and yoy < -threshold:
        add(-_QUARTER_POINTS, f"{metric} {yoy:+.0f}% YoY", False)

    if points > 0 and 1 in forward:
        return "Positive", drivers
    if points < 0 and -1 in forward:
        return "Negative", drivers
    if not forward and yoy is not None and (yoy > alone_up or yoy < -alone_down):
        # Nothing looks ahead, so the quarter decides -- at the higher bars.
        # The drivers name only what decided, not a beat that did not.
        return ("Positive" if yoy > 0 else "Negative"), [f"{metric} {yoy:+.0f}% YoY (no forward signal)"]
    has_facts = bool(drivers or guidance == "maintained" or tone == "steady" or cons == "inline" or yoy is not None
                     or _num("revenue_yoy_pct") is not None or results
                     or _structured_field_is_set(v.get("eps_value")))
    if not has_facts and v.get("sentiment") == "Unknown":
        return "Unknown", drivers
    return "Neutral", drivers


def _thresholds(settings):
    """score_sentiment's three profit bars, from the saved settings."""
    return tuple(float(settings.get(k, d)) for k, d in (("sentiment_profit_yoy_pct", PROFIT_YOY_THRESHOLD_PCT),
                                                        ("sentiment_profit_alone_up_pct", PROFIT_ALONE_UP_PCT),
                                                        ("sentiment_profit_alone_down_pct", PROFIT_ALONE_DOWN_PCT)))


def rescore(view):
    """Decide a finished view's label again, in place, after its broker change was confirmed or taken out
    (news_confirm.check_analyst). From the model's own label, as the first time: score_sentiment keeps its Unknown."""
    from stock_data import load_settings
    first = {**view, "sentiment": view.get("model_sentiment") or view.get("sentiment")}
    view["sentiment"], view["sentiment_drivers"] = score_sentiment(first, *_thresholds(load_settings()))


# How far after a quarter's end its results can be announced and still be "the
# same quarter" when matching Yahoo's figure to the news (India's deadline is 45
# days, 60 for Q4; US 40-60), with margin.
YAHOO_QUARTER_MATCH_DAYS = 100


def _quarter_end(label):
    """Last day of a Reported Qtr label: calendar "Q2 2026" (US listings) or
    Indian fiscal "Q1 FY27" (Apr-Jun 2026). None if unparseable."""
    text = str(label or "").strip()
    m = re.fullmatch(r"Q([1-4]) (\d{4})", text)
    if m:
        year, cq = int(m.group(2)), int(m.group(1))
    else:
        m = re.fullmatch(r"Q([1-4]) FY(\d{2})", text)
        if not m:
            return None
        q, fy_end = int(m.group(1)), 2000 + int(m.group(2))
        year, cq = (fy_end, 1) if q == 4 else (fy_end - 1, q + 1)
    month = cq * 3
    return date(year, month, calendar.monthrange(year, month)[1])


def _yahoo_results_yoy(row, report_date):
    """{"profit": (pct, source, metric) | None, "revenue": (pct, source) | None}
    from the snapshot row's Yahoo quarterly growth, when its quarter is the one
    announced on `report_date`; None when it is not (or there is nothing).

    The fallback for news that gave a quarter's figures as absolutes ("PAT Rs 32
    cr, revenue Rs 262 cr") with no year-ago comparison -- the commonest shape
    for Indian results. Profit is net-profit growth (Yahoo's
    earningsQuarterlyGrowth), else diluted-EPS growth; revenue is Yahoo's
    revenueGrowth. Without a report date there is no way to tell it is the same
    quarter, so nothing is guessed."""
    row = row or {}
    end = _quarter_end(row.get("reported_qtr"))
    if end is None or report_date is None:
        return None
    if not 0 <= (report_date - end).days <= YAHOO_QUARTER_MATCH_DAYS:
        return None
    label = row.get("reported_qtr")

    def _num(key):
        # The same range as a figure the model extracted (_parse_pct): Yahoo's
        # growth off a near-zero base is not a reading either. On 2026-11-15
        # three stored views carried profit growth beyond it (one +12,825%),
        # and with no forward signal that number decides the label alone.
        x = row.get(key)
        if not isinstance(x, (int, float)) or isinstance(x, bool):
            return None
        lo, hi = _PROFIT_YOY_RANGE
        return float(x) if math.isfinite(x) and lo <= x <= hi else None

    profit = None
    pat, eps = _num("qtr_profit_growth"), _num("qtr_eps_growth")
    # Opposite directions mean one of them is wrong, and nothing says which: on
    # 2026-10-03 five of 96 tickers read like that (one -36% profit, +39% EPS).
    # The quarter can decide a label alone now, so no figure beats a guess.
    if not (pat is not None and eps is not None and (pat > 0) != (eps > 0)):
        for x, metric in ((pat, "PAT"), (eps, "EPS")):
            if x is not None:
                profit = (x, f"Yahoo {metric} YoY, {label}", metric)
                break
    revenue = (_num("qtr_revenue_growth"), f"Yahoo revenue YoY, {label}") if _num("qtr_revenue_growth") is not None else None
    if profit is None and revenue is None:
        return None
    return {"profit": profit, "revenue": revenue}


# Short tag shown next to the Sentiment label: explicit guidance first, since
# rule 7 makes it the strongest input; the softer outlook tone only when there
# is no guidance change.
_GUIDANCE_ARROWS = {"raised": "↑", "lowered": "↓", "maintained": "="}
_OUTLOOK_ARROWS = {"improving": "↑", "cautious": "↓", "steady": "="}


def evidence_tag(view):
    """The short tag beside the Sentiment label: the forward-looking signals
    first, then the quarter's facts, e.g. "Upgrade · Outlook ↑ · Profit +22%"
    -- at most three, or "" when there are none. Explicit guidance hides the
    softer outlook tone. Callers skip the tag for a view _validate_sentiment has
    ruled stale or data-less."""
    view = view or {}
    parts = []
    g = (view.get("guidance_change") or "").strip().lower()
    if g in _GUIDANCE_ARROWS:
        parts.append(f"Guidance {_GUIDANCE_ARROWS[g]}")
    c = view.get("guidance_vs_consensus")
    if c in ("above", "below") and view.get("guidance_consensus_quote"):
        parts.append("Guide > est." if c == "above" else "Guide < est.")
    a = counted_analyst(view)[0]
    if a:
        parts.append(a.title())
    o = (view.get("outlook_tone") or "").strip().lower()
    if g not in _GUIDANCE_ARROWS and o in _OUTLOOK_ARROWS and view.get("outlook_quote"):
        parts.append(f"Outlook {_OUTLOOK_ARROWS[o]}")
    r = view.get("results_vs_estimate")
    if r in ("beat", "miss"):
        parts.append("Beat est." if r == "beat" else "Missed est.")
    y = view.get("profit_yoy_pct")
    if isinstance(y, (int, float)) and not isinstance(y, bool):
        parts.append(f"Profit {y:+.0f}%")
    return " · ".join(parts[:3])


def _is_valid_view(view):
    if not view:
        return False
    sentiment = view.get("sentiment")
    # "Unknown" is a legitimate terminal state (e.g. no news found) and must
    # NOT be treated as a failed generation, or the refresh loop would keep
    # the previous (possibly hallucinated) verdict forever.
    if sentiment not in ("Positive", "Neutral", "Negative", "Unknown"):
        return False
    # Test the sentinel this module actually writes, not free text. This used
    # to be `"error" in str(view).lower() or "pending" in str(view).lower()` --
    # str(view) includes news_used, i.e. up to a kilobyte of raw search output,
    # so a legitimate view whose news mentioned "FDA approval pending" or
    # "margin of error" was classified as a failed generation and discarded.
    # Nothing tripped it in the current data, but the blast radius grew with
    # every headline the search stage returned.
    if view.get("model_used") == "Error":
        return False
    if str(view.get("reasoning", "")).startswith("Analysis pending -- "):
        return False
    return True

def _view_age_days(view):
    """Age of a view in days, or None if as_of is missing/unparseable."""
    as_of = (view or {}).get("as_of")
    if not as_of:
        return None
    try:
        # Timestamps are stored as "YYYY-MM-DD HH:MM" (UTC). Normalize the
        # space to 'T' so fromisoformat works on Python < 3.11 too.
        ts = datetime.fromisoformat(as_of.replace(" ", "T", 1))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - ts).total_seconds() / 86400
    except Exception:
        return None

def _field_has_data(field_val):
    """True if a schema text field contains real data (not N/A-like)."""
    val = (field_val or "").strip()
    if not val:
        return False
    low = val.lower()
    if low in ("n/a", "none", "nil", "na"):
        return False
    return not any(m in low for m in ("n/a", "not available", "no news", "no data"))

def _field_is_placeholder(field_val):
    """True if the field, AS A WHOLE, is just an N/A-style placeholder — not
    merely containing an N/A fragment for one sub-value amid real data (e.g.
    "Revenue Rs 582 cr, EPS N/A" is NOT a placeholder; `_field_has_data`'s
    substring check would wrongly say it is, since "n/a" appears inside it).
    Case/whitespace-normalized so "n/a", "N/A ", "Not Available" etc. all
    count consistently, unlike the old exact `!= "N/A"` check."""
    v = (field_val or "").strip().lower()
    return v in ("", "n/a", "na", "none", "nil", "not available", "no data", "no news")

def _structured_field_is_set(val):
    """True if a structured evidence field (eps_value/guidance_change/
    analyst_action) holds a real, non-null/none/N-A value. Unlike
    `_field_has_data`, this does not look for substrings inside free text —
    the model must commit to an explicit value or an explicit null/"none"."""
    val = (val or "").strip().lower()
    return bool(val) and val not in ("none", "n/a", "na", "null")

def _has_hard_evidence(view):
    """True if the view contains current-quarter EPS, explicit guidance, or an
    analyst action. Revenue/revenue-growth figures alone do NOT count.

    Prefers the structured fields (eps_value/guidance_change/analyst_action)
    the model must now explicitly commit to, since free-text substring checks
    (the old approach) let vague mentions like "EPS: N/A (pending)" pass as
    evidence just because the word "eps" appeared. Falls back to the legacy
    free-text check only for cached views generated before this schema.
    """
    if any(k in view for k in ("eps_value", "guidance_change", "analyst_action",
                               "profit_yoy_pct", "results_vs_estimate", "guidance_vs_consensus")):
        yoy = view.get("profit_yoy_pct")
        return (
            _structured_field_is_set(view.get("eps_value"))
            or _structured_field_is_set(view.get("guidance_change"))
            or _structured_field_is_set(view.get("analyst_action"))
            or (isinstance(yoy, (int, float)) and not isinstance(yoy, bool))
            or view.get("results_vs_estimate") in ("beat", "miss", "inline")
            # A quoted outlook decides on its own now (score_sentiment), so a
            # verdict resting on one is supported, not "partial".
            or (bool(view.get("outlook_quote"))
                and (view.get("outlook_tone") or "").strip().lower() in ("improving", "cautious"))
            or (bool(view.get("guidance_consensus_quote"))
                and view.get("guidance_vs_consensus") in CONSENSUS_COMPARISONS)
        )
    if _field_has_data(view.get("future_guidance")) or _field_has_data(view.get("analyst_coverage")):
        return True
    earnings = (view.get("earnings_summary") or "").lower()
    if earnings and "eps" in earnings and "eps n/a" not in earnings and "eps not" not in earnings:
        return True
    return False

def _fetch_last_reported_earnings_date(ticker, timeout=15):
    """Best-effort, no-guessing lookup of the most recent CONFIRMED (already
    reported, not estimated) earnings date via yfinance.

    Returns a date, or None if unavailable/unverifiable. Callers must fail
    OPEN on None — small/mid-cap coverage (especially India) is patchy, and
    treating "yfinance has no data" the same as "no earnings reported" would
    wrongly zero out legitimate results just because of a data-source gap.

    Timeout-guarded (unlike a bare call) because this runs once per ticker in
    the sequential GitHub Actions refresh loop, and GitHub-hosted runners
    share IP ranges Yahoo Finance sometimes rate-limits/slows -- a hang here
    with no timeout would stall the whole batch job. The guard is
    llm_util.call_with_timeout (a daemon thread): the ThreadPoolExecutor it
    replaces abandoned a non-daemon worker that the interpreter then joined at
    exit, the same hang the Gemini wrapper was fixed for. An earlier version
    referenced concurrent.futures without importing it, so every call raised
    NameError, failed open to None, and the STALE_QUARTER guard never fired --
    which is why the lookup below is exercised by a check, not trusted.
    """
    try:
        try:
            df = llm_util.call_with_timeout(
                lambda: yf.Ticker(ticker).get_earnings_dates(limit=8), timeout, name="yf.earnings_dates")
        except TimeoutError:
            df = None
        if df is None or df.empty:
            return None
        today = datetime.now(timezone.utc).date()
        has_reported_col = "Reported EPS" in df.columns
        for idx, row in df.sort_index(ascending=False).iterrows():
            d = idx.date() if hasattr(idx, "date") else idx
            if d > today:
                continue
            if has_reported_col:
                val = row.get("Reported EPS")
                if val is None or val != val:  # NaN check without a pandas import
                    continue
            return d
        return None
    except Exception:
        return None

def _check_quarter_freshness(model_earnings_date, real_last_earnings_date, market, ticker=None, window_days=None):
    """Pure comparison (no I/O) — True if the model's claimed earnings date is
    consistent with the actual last-reported date, or if there isn't enough
    signal to contradict the model (fail open).

    Only returns False when a CONFIRMED earnings report exists inside the
    search window (so the model should have found and cited it) and the
    model either didn't cite a date or cited one that doesn't match.
    """
    if real_last_earnings_date is None:
        return True
    window = window_days or search_window_days(market, ticker)
    today = datetime.now(timezone.utc).date()
    if (today - real_last_earnings_date).days > window:
        return True  # nothing new expected within the search window either way

    # A missing or unparseable date is NOT evidence that the model analysed the
    # wrong quarter -- it only means it didn't cite a release date, which
    # Indian coverage frequently doesn't state. This used to `return False`,
    # and it was the single largest source of destroyed verdicts: of the 31
    # Indian tickers inside the window, 14 gave no date, and every one was
    # forced to Unknown despite carrying EPS/guidance/analyst evidence.
    # Thin evidence is NO_DATA's and PARTIAL's job to judge, below -- not this
    # function's.
    if not model_earnings_date:
        return True
    try:
        model_date = datetime.strptime(model_earnings_date, "%Y-%m-%d").date()
    except Exception:
        return True

    # Only flag when we can POSITIVELY show an older quarter was used. The old
    # test was abs(delta) <= 10, which encodes the US convention of announcing
    # within ~2 weeks of quarter-end. Indian companies report Q1 FY27 (ending
    # Jun 30) between late July and mid-August, so a model citing the quarter
    # END -- 2026-06-30 against a 2026-07-24 release -- could never pass, and
    # 5 more tickers died that way. Anything inside one reporting period of the
    # real release belongs to that release.
    return model_date >= real_last_earnings_date - timedelta(days=QUARTER_SPAN_DAYS)

def _validate_sentiment(view):
    """Deterministic post-hoc guard (independent of prompt compliance).

    Returns (sentiment, flag) where flag is:
      ""             -> keep the view as-is
      "STALE"        -> as_of older than SENTIMENT_STALE_DAYS
      "STALE_QUARTER"-> a confirmed earnings report exists that the model's
                        news/reasoning didn't verifiably account for
      "NO_DATA"      -> all three data fields missing/"N/A"
      "PARTIAL"      -> only revenue/soft data; no EPS/guidance/analyst
                        evidence, so a directional verdict is capped at
                        "Neutral"
      "NO_EVIDENCE"  -> the model itself returned "Neutral" for want of hard
                        evidence. Verdict unchanged; the flag exists because
                        "we found nothing solid" and "the picture is genuinely
                        balanced" are different claims that rendered
                        identically. The worked example was an India small-cap: bullish
                        -sounding prose (expansion plans, a "Strong Buy" from
                        an algorithmic site) whose only real number -- EPS
                        Rs 7.59 -- belonged to the PREVIOUS quarter, correctly
                        refused. 9 of 117 views are in this state (a further 2
                        evidence-less Neutrals resolve to NO_DATA first, since
                        all three of their text fields are placeholders too).

    Note PARTIAL cannot fire on its own: the prompt's own rules 2-3 already
    force an evidence-less directional call down to "Neutral" before the guard
    sees it, so the case reaches here as Neutral, not as Positive/Negative.
    PARTIAL is kept as the belt to the prompt's braces (it catches a model that
    ignores the rules, and every cached pre-schema view), while NO_EVIDENCE is
    what actually labels the live data.
    """
    if not view:
        return "Unknown", "NO_DATA"
    age = _view_age_days(view)
    if age is not None and age > SENTIMENT_STALE_DAYS:
        return "Unknown", "STALE"
    if view.get("quarter_verified") is False:
        return "Unknown", "STALE_QUARTER"
    fields = ["earnings_summary", "future_guidance", "analyst_coverage"]
    if not any(not _field_is_placeholder(view.get(f)) for f in fields):
        return "Unknown", "NO_DATA"
    sentiment = view.get("sentiment", "Unknown")
    if sentiment in ("Positive", "Negative") and not _has_hard_evidence(view):
        return "Neutral", "PARTIAL"
    if sentiment == "Neutral" and not _has_hard_evidence(view):
        # Verdict deliberately unchanged -- Neutral IS the right answer on no
        # evidence. Only the label is added, so filters and sorting (which read
        # the verdict, not the flag) are untouched.
        return "Neutral", "NO_EVIDENCE"
    return sentiment, ""


# --- The Sentiment column (owner, 2026-11-29): the Stage export's words AND the AI rule's signals -------------------
# The AI rule (score_sentiment) let one quoted "cautious" line (-6) or one downgrade (-3) outvote a quarter that could
# add at most +2: on 2026-11-29, 11 of its 20 Negatives were stocks the uploaded export rated Strong or Excellent with
# Optimistic or Bullish management, 6 of them on a single cautious quote. The owner's rule ("option C"): start from the
# export's Curr Result and Curr Mgmt (stage_analysis.py) and add the signals the AI rule reads, each at a small weight,
# so a clash between the two lands on Neutral instead of flipping the label -- without counting anything twice: the
# outlook tone and the guidance only fill a missing Curr Mgmt (the two guidance signals then capped together at +/-2),
# a beat / miss only a missing Curr Result, and the profit change is left out (Curr Result rates the quarter). A
# named firm's upgrade / downgrade is the one AI signal that always counts. A stock the export has no word for (an
# ETF, a stock not in the upload) keeps the AI rule unchanged. Prev Result / Prev Mgmt are shown as a trend, never
# counted. Owner's choices, all of them: the combination, the weights below, the AI rule as the fallback, the job
# kept, the previous quarter shown only, the +/-2 cut-off.
SENTIMENT_RESULT_POINTS = {"Excellent": 2, "Strong": 1, "Average": 0, "Neutral": 0, "Weak": -1, "Poor": -2}
# Optimistic is 0, not +1 (owner, 2026-12-27). It is the export's most common management word (55 of 155 rated stocks),
# so Strong + Optimistic alone made a stock Positive, and it did not go with better returns: over two results seasons
# (from 2026-08-31 and 2026-11-20) 40% of Optimistic stocks beat their market's median, against 60% of Bullish and 56%
# of Neutral, and below half in India and the US alike. Scored on results and management alone, the share of Positive
# stocks beating the median went from 53% to 59%. Two seasons of a hand-picked list: test again with more history.
SENTIMENT_MGMT_POINTS = {"Bullish": 2, "Optimistic": 0, "Neutral": 0, "Cautious": -1, "Bearish": -2, "Poor": -2}
# How the words rank against each other, for the quarter-on-quarter trend only: Optimistic -> Neutral is a weaker tone
# although both score 0. Never points.
SENTIMENT_MGMT_RANK = {**SENTIMENT_MGMT_POINTS, "Optimistic": 1}
SENTIMENT_GUIDANCE_POINTS = 2   # guidance raised / lowered
SENTIMENT_SIGNAL_POINTS = 1     # outlook, guidance vs consensus, named-firm action, beat / miss
SENTIMENT_NEWS_POINTS = 1       # a material news event (Expert Take's news step), while under 14 days old
# The negative events Sentiment counts: big shocks only (owner, 2026-11-29). Expert Take's risk list was built for an
# FYI flag, and on the day this went live it flagged 43 of the 106 export-rated stocks -- 16 for promoter selling or
# pledging, 15 for regulatory or legal action -- changing 13 labels. Those stay the Expert Take flag only.
SENTIMENT_NEWS_RISK_CATEGORIES = (
    "plant or operations disruption",
    "accident, fire or safety incident",
    "fraud or accounting irregularities",
    "debt default or credit-rating downgrade",
    "lost major contract or customer",
)
SENTIMENT_CUTOFF = 2            # total >= +2 Positive, <= -2 Negative, else Neutral
# AI views the guard has set aside: their facts are not this quarter's.
_UNUSABLE_FLAGS = ("STALE", "STALE_QUARTER", "NO_DATA")


def _ai_signals(view):
    """[(points, text, kind)] for the AI view's signals, read exactly as score_sentiment reads them (the same quote
    requirements and the same named-firm rule), at the export-based weights. kind is "guidance" (raised / lowered,
    and vs consensus), "outlook", "analyst" or "quarter" (beat / miss): sentiment_for_row counts them by kind."""
    v = view or {}

    def word(key):
        x = v.get(key)
        return x.strip().lower() if isinstance(x, str) else ""

    out = []
    g = word("guidance_change")
    if g == "raised":
        out.append((SENTIMENT_GUIDANCE_POINTS, "Guidance raised", "guidance"))
    elif g == "lowered":
        out.append((-SENTIMENT_GUIDANCE_POINTS, "Guidance lowered", "guidance"))
    tone = word("outlook_tone") if v.get("outlook_quote") else ""
    if tone == "improving":
        out.append((SENTIMENT_SIGNAL_POINTS, "Outlook improving", "outlook"))
    elif tone == "cautious":
        out.append((-SENTIMENT_SIGNAL_POINTS, "Outlook cautious", "outlook"))
    cons = word("guidance_vs_consensus") if v.get("guidance_consensus_quote") else ""
    if cons == "above":
        out.append((SENTIMENT_SIGNAL_POINTS, "Guidance above consensus", "guidance"))
    elif cons == "below":
        out.append((-SENTIMENT_SIGNAL_POINTS, "Guidance below consensus", "guidance"))
    action, firm = counted_analyst(v)
    if action:
        out.append((SENTIMENT_SIGNAL_POINTS if action == "upgrade" else -SENTIMENT_SIGNAL_POINTS,
                    f"{action.title()} by {firm}", "analyst"))
    result = word("results_vs_estimate")
    if result == "beat":
        out.append((SENTIMENT_SIGNAL_POINTS, "Beat consensus estimates", "quarter"))
    elif result == "miss":
        out.append((-SENTIMENT_SIGNAL_POINTS, "Missed consensus estimates", "quarter"))
    return out


def _trend(prev, curr, rank, what):
    """'Results improving (Strong -> Excellent)' when both quarters have a known word and its rank moved."""
    if prev in rank and curr in rank and rank[prev] != rank[curr]:
        word = "improving" if rank[curr] > rank[prev] else "weakening"
        return f"{what} {word} ({prev} → {curr})"
    return None


def countable_news(expert_view, today=None):
    """The keys ("news_upside", "news_risk") of the material news events Expert Take's news step recorded that Sentiment
    counts once confirmed: still active (expert_views.news_upside_active / news_risk_active: dated within
    EXPERT_NEWS_WINDOW_DAYS, quoted, in a listed category), and a negative one only when it is a big shock
    (SENTIMENT_NEWS_RISK_CATEGORIES); the rest of the risk list stays Expert Take's FYI flag."""
    from expert_views import news_risk_active, news_upside_active
    v = expert_view or {}
    up, risk = v.get("news_upside"), v.get("news_risk")
    out = ["news_upside"] if news_upside_active(up, today) else []
    if news_risk_active(risk, today) and risk.get("category") in SENTIMENT_NEWS_RISK_CATEGORIES:
        out.append("news_risk")
    return out


def _confirmed_news(expert_view, today=None):
    """{key: event} for the countable events the second question confirmed (news_confirm, owner 2026-12-27)."""
    return {k: expert_view[k] for k in countable_news(expert_view, today) if expert_view[k].get("check") == "confirmed"}


def _news_events(expert_view, today=None):
    """[(points, text, quote)] for the confirmed news events. Owner, 2026-11-29: a very large order, a plant shutdown or
    an accident is a surprise neither export column rates, so it always counts, +/-SENTIMENT_NEWS_POINTS each."""
    return [(SENTIMENT_NEWS_POINTS if k == "news_upside" else -SENTIMENT_NEWS_POINTS,
             f"News: {e['category']}, {e['date']}", e.get("quote")) for k, e in _confirmed_news(expert_view, today).items()]


def _not_counted(view, expert_view, today=None):
    """[text] for the cell and Claude chat: each news event and broker change the searches reported that would count as
    they told it, but does not, and why (news_confirm). The write-ups are written before the second question, so their
    text can still tell an old order as last week's."""
    out = []
    for key in ("news_upside", "news_risk"):
        e = (expert_view or {}).get(key) or {}
        told = {**e, "date": e.get("said_date") or e.get("date")}
        if countable_news({key: told}, today) and key not in _confirmed_news(expert_view, today):
            why = {"confirmed": f"first announced {e.get('date')}", "wrong": "not what the report says"}
            out.append(f"{e['category']}, {told['date']} ({why.get(e.get('check'), 'not confirmed')})")
    if not counted_analyst(view)[0]:
        said = (view or {}).get("analyst_said") or " by ".join(x for x in analyst_change(view) if x)
        if said:
            why = "no broker's rating change found" if view.get("analyst_check") == "wrong" else "not confirmed"
            out.append(f"{said} ({why})")
    return out


def _scan_signals(row, scan_groups, result_known=True):
    """[(points, text)] for the row's ownership and growth scans (owner, 2026-11-29): any scan in the owner's
    flow_buy group ("Ownership buying") +1, any in the bearish group ("Ownership selling") -1, each at most once; any
    in the growth group +1 only when Curr Result has no word (`result_known` False: Curr Result already rates the
    quarter). The ownership groups read the Wrap scans and further screens too (owner, 2026-12-26), still one point at
    most however many lists name the stock. Strength scans are left out (they feed Conviction). The groups are the owner's (settings.json
    `scan_groups`, edited in Settings; conviction.py) -- no scan name is in this code. The driver text uses the
    groups' names in Settings (conviction.SCAN_GROUP_SHORT)."""
    from conviction import scans_in_group
    out = []
    flow = scans_in_group(row, scan_groups, "flow_buy")
    if flow:
        out.append((1, f"Ownership buying scan: {', '.join(flow)}"))
    bearish = scans_in_group(row, scan_groups, "bearish")
    if bearish:
        out.append((-1, f"Ownership selling scan: {', '.join(bearish)}"))
    # Growth scans rate the quarter, which Curr Result already does: they fill in only when it has no word
    # (blank, Pending, unrecognised), like the beat / miss (owner, 2026-11-29).
    growth = scans_in_group(row, scan_groups, "growth") if not result_known else []
    if growth:
        out.append((1, f"Growth scan (no Curr Result): {', '.join(growth)}"))
    return out


def _rating_signals(row, scan_groups, expert_view, today=None):
    """[(points, text)] for a credit-rating change in the last 90 days (owner, 2026-12-27): a scan in the owner's
    rating_up group +1, one in rating_down -1. The news step counts such a change only for 14 days, and only when the
    search finds it. One change is one point: nothing here while the news event itself is counted (_news_events). A
    downgrade in the news overrides an upgrade scan for the scan's whole 90 days (expert_views.rating_downgrade_known),
    because the export can get the direction wrong."""
    from conviction import scans_in_group
    from expert_views import RATING_DOWNGRADE_CATEGORY, rating_downgrade_known
    counted = {k: str(e["category"]) for k, e in _confirmed_news(expert_view, today).items()}
    out = []
    raised, cut = scans_in_group(row, scan_groups, "rating_up"), scans_in_group(row, scan_groups, "rating_down")
    if cut and counted.get("news_risk") != RATING_DOWNGRADE_CATEGORY:
        out.append((-1, f"Credit rating down scan: {', '.join(cut)}"))
    known = rating_downgrade_known(expert_view, today) if raised else None
    if known:
        out.append((0, f"Credit rating up scan not counted: the news reports a downgrade, {str(known['date'])[:10]}"))
    elif raised and not counted.get("news_upside", "").startswith("credit-rating"):
        out.append((1, f"Credit rating up scan: {', '.join(raised)}"))
    return out


def sentiment_for_row(row, view, expert_view=None, today=None, scan_groups=None):
    """The Sentiment column for one row: {"label", "basis", "drivers", "trend", "points", "flag"}.

    basis "export": the row carries a known Curr Result or Curr Mgmt word (stage_analysis.py attaches them, so
    call this AFTER apply_stage_to_rows). Their points plus the AI view's signals (_ai_signals; none from a view
    the guard set aside) give the total, and SENTIMENT_CUTOFF decides. A Pending result or a word outside the
    lists adds nothing; only when neither side has a known word does the AI rule apply.
    basis "ai": _validate_sentiment(view), unchanged, with the view's own drivers.
    `expert_view` (the ticker's expert_views.json entry) adds its active material news events on the export basis
    (_news_events); `news` carries their quotes for the cell's hover. `scan_groups` (settings.json) adds the
    ownership buying / selling scans, the growth gap-filler (_scan_signals) and the credit-rating scans
    (_rating_signals), also on the export basis only.
    `flag` is always the AI view's guard flag, so the cell can say when its facts were set aside. `not_counted` names
    the news and broker changes found but not counted, and why (_not_counted)."""
    row = row or {}
    ai_label, flag = _validate_sentiment(view or {})
    result, mgmt = row.get("curr_result"), row.get("curr_mgmt")
    r, m = SENTIMENT_RESULT_POINTS.get(result), SENTIMENT_MGMT_POINTS.get(mgmt)
    trend = [t for t in (_trend(row.get("prev_result"), result, SENTIMENT_RESULT_POINTS, "Results"),
                         _trend(row.get("prev_mgmt"), mgmt, SENTIMENT_MGMT_RANK, "Management"))
             if t]
    if r is None and m is None:
        drivers = list((view or {}).get("sentiment_drivers") or []) if flag not in _UNUSABLE_FLAGS else []
        return {"label": ai_label, "basis": "ai", "drivers": drivers, "trend": trend, "points": None, "flag": flag,
                "news": [], "not_counted": _not_counted(view, None) if flag not in _UNUSABLE_FLAGS else [], "ai_label": ai_label}
    parts = []
    if r is not None:
        parts.append((r, f"Results {result}"))
    if m is not None:
        parts.append((m, f"Management {mgmt}"))
    signals = _ai_signals(view) if flag not in _UNUSABLE_FLAGS else []
    # No double counting (owner, 2026-11-29): the outlook is management's tone, which Curr Mgmt already is, and a beat
    # or miss judges the quarter, which Curr Result already rates -- each counts only to fill that side when the
    # export has no word for it (blank, Pending, unrecognised; "Neutral" is a word). On 2026-11-29 the outlook
    # agreed with Curr Mgmt on 24 of 47 stocks and a beat / miss with Curr Result on 41 of 62, so counting both
    # gave a stock an extra point for being described twice.
    # Guidance too (owner, the same day): what management guides is part of what Curr Mgmt rates, so guidance
    # raised / lowered and vs consensus count only when Curr Mgmt has no word, like the outlook.
    signals = [x for x in signals
               if not (x[2] in ("outlook", "guidance") and m is not None) and not (x[2] == "quarter" and r is not None)]
    # One guidance event counts once: raised / lowered (+/-2) and vs consensus (+/-1) together are capped at
    # +/-SENTIMENT_GUIDANCE_POINTS (owner's cap), so "lowered and below consensus" is -2, not -3.
    guidance = [x for x in signals if x[2] == "guidance"]
    others = [x for x in signals if x[2] != "guidance"]
    if guidance:
        g_total = sum(p for p, _t, _k in guidance)
        g_capped = max(-SENTIMENT_GUIDANCE_POINTS, min(SENTIMENT_GUIDANCE_POINTS, g_total))
        g_text = " + ".join(t if i == 0 else t.replace("Guidance ", "") for i, (_p, t, _k) in enumerate(guidance))
        parts.append((g_capped, g_text + (" (capped)" if g_capped != g_total else "")))
    parts += [(p, t) for p, t, _k in others]
    news = _news_events(expert_view, today)
    parts += [(p, t) for p, t, _q in news]
    parts += _scan_signals(row, scan_groups, result_known=r is not None)
    parts += _rating_signals(row, scan_groups, expert_view, today)
    total = sum(p for p, _ in parts)
    label = "Positive" if total >= SENTIMENT_CUTOFF else ("Negative" if total <= -SENTIMENT_CUTOFF else "Neutral")
    drivers = [f"{text[:-len(' (capped)')]} ({p:+d}, capped)" if text.endswith(" (capped)") else f"{text} ({p:+d})"
               for p, text in parts]
    return {"label": label, "basis": "export", "drivers": drivers, "trend": trend, "points": total, "flag": flag,
            "news": [{"text": t, "points": p, "quote": q} for p, t, q in news],
            "not_counted": _not_counted(view if flag not in _UNUSABLE_FLAGS else None, expert_view, today),
            "ai_label": ai_label}


def reasoning_note(detail):
    """The words to put before the AI view's reasoning when that reasoning argues for another label (owner, 2026-11-29):
    the write-up is the AI rule's own case (score_sentiment, e.g. "Negative because guidance came in below consensus"),
    while on the export basis the label is Curr Result + Curr Mgmt plus the small signals -- shown together, the hover and
    Claude chat read as a contradiction. None when the two agree, on the AI basis (the reasoning IS the rule there), or
    when the guard set the view aside (sentiment_flag_note says so already)."""
    d = detail or {}
    own = d.get("ai_label")
    if d.get("basis") != "export" or own not in ("Positive", "Negative", "Neutral") or own == d.get("label"):
        return None
    if d.get("flag") in _UNUSABLE_FLAGS:
        return None
    return (f"AI write-up -- its own call was {own}, under the AI-only rule; not used for this label, which the "
            f"results and management words decide (see Decided by)")

def build_sentiment_prompt(company_name, ticker, news_text, threshold=PROFIT_YOY_THRESHOLD_PCT,
                           alone_up=PROFIT_ALONE_UP_PCT, alone_down=PROFIT_ALONE_DOWN_PCT):
    """The reasoning-stage prompt. Extracted from generate_fundamental_view so
    the targeted follow-up pass (see needs_targeted_retry) can rebuild it with
    the extra search output appended, instead of keeping a second copy that
    would drift the moment these rules are tuned -- the same reasoning behind
    expert_views.build_expert_prompt."""
    return f"""You are a fundamental equities analyst. Review the provided news facts for {company_name} (Ticker: {ticker}) and extract the current quarter's Earnings, Guidance, and Analyst Coverage. Evaluate the overall fundamental sentiment and provide your reasoning.

======================================================================
RECENT FUNDAMENTAL NEWS & ANNOUNCEMENTS
======================================================================
{news_text}
======================================================================

CRITICAL RULES (these override everything else):
1. If the news text says "No recent fundamental news found" or is empty, set "sentiment" to "Unknown" and all other fields (including the structured ones below) to "N/A"/null. Never guess or hallucinate a sentiment based on the company's past history, sector trends, or general knowledge.
2. Sentiment is FORWARD-LOOKING. It is decided mainly by: (a) guidance RAISED or LOWERED (rule 7; outweighs all the rest together); (b) management's own quoted outlook for the coming quarters, improving or cautious (rule 8; outweighs (c) or (d) on its own); (c) an upgrade or downgrade by a named firm (rule 9); (d) guidance ABOVE or BELOW analysts' consensus, as the news itself states it (rule 11). Each of these decides on its own; opposite ones weigh against each other. The quarter just reported is backward-looking. When any of (a)-(d) points a direction, the quarter can only tip a balance between them -- profit up or down more than {threshold:g}% year on year, or a beat or miss of a stated consensus -- and never outweighs them. When none of (a)-(d) points a direction, the quarter decides: profit up more than {alone_up:g}% year on year is "Positive", down more than {alone_down:g}% is "Negative", anything less is "Neutral". A beat or miss alone never decides. Revenue growth is recorded but does not count.
3. A directional verdict ("Positive"/"Negative") REQUIRES one of (a)-(d) to be recorded -- in guidance_change, in outlook_tone with outlook_quote, in analyst_action with analyst_firm, or in guidance_vs_consensus with guidance_consensus_quote -- not a vague or partial mention; or, with none of them, a profit change beyond the rule-2 bars recorded in profit_yoy_pct. Otherwise the sentiment is "Neutral" (or "Unknown" under rule 1). Do not infer sentiment from company reputation, sector trends, or past performance.
4. "earnings_report_date" is the date the results were ANNOUNCED (YYYY-MM-DD), not the date the quarter ended. For example, an Indian company reporting Q1 FY27 (quarter ending 2026-06-30) in late July announces on roughly 2026-07-24 — use the announcement date. If the news does not state one, set it to null; do NOT guess, and do NOT substitute the quarter-end date.
5. Setting "earnings_report_date" to null does not invalidate the rest of your answer. Judge "sentiment" from the facts you actually found, using rules 1-3 above. Report only what the news supports.
6. The news above is ordered newest first and each item carries its date. Where several items bear on the same thing, judge on the MOST RECENT one: an older item never overrides a newer one. A downgrade last week outranks an upgrade a month ago, and the latest guidance is the guidance. Prefer the newest EPS figure for the current quarter over any earlier restatement of it.
7. Forward guidance outranks everything else, the reported quarter included: an EPS beat with LOWERED guidance is "Negative", and an EPS miss with RAISED guidance can be "Positive"; a guidance change also outweighs an opposite outlook tone, analyst action or consensus comparison, so RAISED guidance that is still below consensus is "Positive" and LOWERED guidance still above consensus is "Negative". "Maintained" guidance is neutral on its own, so the outlook and analyst actions decide (or, with neither, the quarter at rule 2's bars). Rule 6 still applies across dates.
8. If there is no explicit guidance change, record management's own stated outlook for the coming quarters as "outlook_tone" ("improving" | "steady" | "cautious"), with "outlook_quote" holding management's exact words and the date. Only management's statements about the next few quarters count -- not analyst opinion, not past results, and not multi-year aspirations such as a 5-year CAGR target. With no such statement, set both to null. A quoted outlook decides the sentiment on its own (rule 2): "improving" is "Positive" and "cautious" is "Negative", unless a guidance change outweighs it, or an opposite analyst action and consensus comparison together cancel it; "steady" is neutral. A tone without management's own words is not an outlook.
9. "analyst_action" is an upgrade or downgrade by a named brokerage, investment bank or research-house analyst, and "analyst_firm" must name that firm. A rating produced by an algorithm or a website -- quant scores, star or "smart" ratings, stock-screening sites (e.g. StockInvest.us, MarketsMojo, Zacks Rank, TipRanks, Simply Wall St, Trendlyne), or a contributor article on Seeking Alpha -- is NOT an analyst action: set "analyst_action" and "analyst_firm" to null. Price-target changes and reiterated ratings are not upgrades or downgrades either.
10. The reported quarter is recorded in these fields (it weighs little, rule 2). "profit_yoy_pct" is the latest quarter's year-on-year % change in diluted EPS, or in net profit/PAT when EPS is not reported -- say which in "profit_metric" ("EPS" or "PAT"). Use the change the news states, or compute it from the current and year-ago quarter's figures when both are given. Set it to null when neither is given, or when the year-ago quarter was a loss. "revenue_yoy_pct" is the same quarter's year-on-year % change in revenue/sales, on the same basis (stated, or computed from both quarters' figures; else null). "results_vs_estimate" is "beat", "miss" or "inline" ONLY when the news states a consensus/analyst estimate for those results; otherwise null.
11. "guidance_vs_consensus" is "above", "below" or "inline" ONLY when the news itself compares the company's new guidance with analysts' consensus or Street estimates (e.g. "Q3 revenue guided to $54B, above the $52B consensus"); "guidance_consensus_quote" holds that comparison in the news's words, with its date. Do not work out the consensus yourself, and do not use estimates for the quarter just reported (that is results_vs_estimate). With no such comparison, set both to null.

Return ONLY a valid JSON object matching this schema:
{{
  "earnings_summary": "Q2 EPS beat by $0.05, Revenue $1.2B (+10% YoY) (or 'N/A if no news')",
  "future_guidance": "Maintained full-year revenue guidance; raised EPS guidance (or 'N/A if no news')",
  "analyst_coverage": "Upgraded by Morgan Stanley to Overweight (PT $150) (or 'N/A if no news')",
  "earnings_report_date": "2026-07-17" or null,
  "eps_value": "$2.02 actual vs $1.89 est." or null,
  "guidance_change": "raised" | "lowered" | "maintained" | null,
  "analyst_action": "upgrade" | "downgrade" | null,
  "analyst_firm": "Morgan Stanley" or null,
  "profit_metric": "EPS" | "PAT" | null,
  "profit_yoy_pct": 22.5 or null,
  "revenue_yoy_pct": 18.0 or null,
  "results_vs_estimate": "beat" | "miss" | "inline" | null,
  "guidance_vs_consensus": "above" | "below" | "inline" | null,
  "guidance_consensus_quote": "Newswire on 2026-07-24: 'Q3 revenue guidance of $54B tops the $52B consensus'" or null,
  "outlook_tone": "improving" | "steady" | "cautious" | null,
  "outlook_quote": "Management on 2026-07-24: 'we expect demand to stay strong next quarter'" or null,
  "sentiment": "Positive" | "Neutral" | "Negative" | "Unknown",
  "reasoning": "Explain why you chose this sentiment based on the facts."
}}"""


def _anchor_earnings_date(view):
    """The date a targeted re-query can aim at: the announcement date the model
    cited, else the confirmed one from yfinance. "YYYY-MM-DD", or None."""
    for key in ("earnings_report_date", "real_earnings_date"):
        val = (view or {}).get(key)
        if val:
            return str(val)[:10]
    return None


def needs_targeted_retry(view, market=None, ticker=None):
    """True if the broad search came back with no hard numbers even though we
    KNOW the company reported, and when -- so a narrower query has something to
    aim at.

    This is the case that motivated it: for an India small-cap the broad search found the Q1 FY27 results
    were announced on 2026-08-10 but returned no revenue or EPS for that
    quarter (the only figures it surfaced belonged to the previous one, which
    it correctly refused to use), so the view landed on an unexplained Neutral
    while the numbers were publicly available all along.

    Deliberately narrow, because every True here costs one extra search plus
    one extra reasoning call:
      - no hard evidence yet, and the verdict is Neutral/Unknown (a directional
        verdict already rests on something, so there is nothing to chase);
      - an announcement date exists, so the query has an anchor;
      - that date sits inside the window the first search already covered, so
        we are not chasing an old quarter.
    On 2026-09-03's store this fires for 3 of 117 tickers (all India
    small-caps) -- 6 more are evidence-less but have no report
    inside the window to chase (US names last reported 49-100 days ago),
    which is a genuine absence of recent news rather than a search miss. So the
    cost is ~+2.6% of the run's calls, not one extra pass per Neutral.
    """
    if not view or _has_hard_evidence(view):
        return False
    if view.get("sentiment") not in ("Neutral", "Unknown"):
        return False
    anchor = _anchor_earnings_date(view)
    if not anchor:
        return False
    try:
        reported = datetime.strptime(anchor, "%Y-%m-%d").date()
    except Exception:
        return False
    days_ago = (datetime.now(timezone.utc).date() - reported).days
    # The window this view was actually searched with (search_window_for),
    # falling back to the floor for views stored before it was recorded.
    return 0 <= days_ago <= (view.get("search_window_days") or search_window_days(market, ticker))


def fetch_targeted_earnings_numbers(client, ticker, company_name, market, announced_on):
    """One narrow grounded search for exactly the figures the broad search
    missed, anchored to the announcement date.

    Same ladder as the broad pass -- three attempts on SEARCH_MODEL, each on a
    different API key -- and built from the same constant, so the two grounded
    searches cannot drift apart.

    This used to LEAD with 31b, on the theory that a second attempt wants a
    different reader of the same web rather than a re-roll of the one that came
    back empty. The 2026-09-17 runs measured that reader: models/gemma-4-31b-it
    answered 0 of 40 calls across two independent runs (overwhelmingly 500
    INTERNAL) while 26b failed about 17% of ~139. A different reader is worth
    nothing when it is not reading, and leading with it spent two rungs -- up to
    120s each, plus the backoff -- before every targeted search reached the model
    that answers.

    The ladder itself is not optional. Measured live on one India ticker: a first
    call timed out at 120s and a second identical call answered in 85s with the
    exact figures. These grounded searches are simply slow, so a single-shot
    attempt -- what this function did when first written -- loses the numbers
    roughly as often as it finds them. Worst case is ~6 minutes per triggered
    ticker (3 tiers x 120s); since the search window went to 50 days that fires
    for ~25 tickers a run rather than ~7, so it is a real share of the job's
    3-4 hours now, not noise.

    Never raises -- this is an enhancement pass on a view that already exists,
    so a failure must leave that view exactly as it was.
    """
    from stock_data import get_exchange_label

    bare = ticker.rsplit(".", 1)[0] if ticker.endswith((".NS", ".BO")) else ticker
    name = f"{company_name} ({bare})" if company_name and company_name != ticker else bare
    exchange = get_exchange_label(market, ticker)

    prompt = (
        f"{exchange} stock {name} announced quarterly results on {announced_on}. "
        f"Report ONLY the headline figures from THAT results announcement: revenue, "
        f"net profit/PAT, and EPS, with the year-over-year change if stated, and name "
        f"the quarter (e.g. Q1 FY27). Also report any analyst rating change or price "
        f"target issued in response to it. "
        f"Give exact numbers with their units. If you cannot find the figures for that "
        f"specific announcement, output nothing at all -- do not substitute another "
        f"quarter's numbers and do not estimate."
    )
    from stock_data import load_settings
    settings = load_settings()
    search_budget = model_settings.search_budget("F2", settings)
    resp, used = llm_util.run_model_ladder(
        client, prompt,
        model_settings.tiers("F2", settings),
        lambda m: model_settings.search_config(m, search_budget), label="targeted-earnings", subject=ticker,
        on_success=llm_util.SearchReplyCheck(),
    )
    if used is None or llm_util.unsearched_nothing(resp):
        return ""
    return (resp.text or "").strip()


def generate_fundamental_view(client, row_data, news_text=None, news_source=None, is_retry=False):
    ticker = row_data.get("ticker", "UNKNOWN")
    market = row_data.get("market", "us_invested")
    company_name = row_data.get("company_name", ticker)

    # The confirmed last-results date: looked up BEFORE the search so the
    # window can reach back to it (search_window_for), and reused by
    # _finalize's quarter check -- once per call, never twice (it used to be
    # re-fetched for the targeted retry). Lazy, so a caller that supplies
    # news_text and never reaches _finalize makes no Yahoo call at all.
    _lookup = {}

    def _report_and_window():
        if not _lookup:
            real = _fetch_last_reported_earnings_date(ticker)
            _lookup.update(real=real, window=search_window_for(ticker, real, market))
        return _lookup["real"], _lookup["window"]

    if news_text is None:
        _real_date, window_days = _report_and_window()
        try:
            news_text, news_source = fetch_fundamental_news(client, ticker, market, company_name, is_retry=is_retry,
                                                            window_days=window_days)
        except TimeoutError:
            # Let the requeue signal through. fetch_fundamental_news raises this
            # on a first-pass ladder exhaustion specifically so the caller can
            # retry it later -- but TimeoutError subclasses OSError subclasses
            # Exception, so the blanket handler below used to swallow it. The
            # result: refresh_fundamentals' retry_queue was always empty and its
            # entire retry phase (~50 lines, including a 30s backoff) had never
            # once executed.
            raise
        except Exception as e:
            print(f"  [fundamental news fetch failed/timeout] {ticker}: {e} -> Proceeding with fallback")
            news_text, news_source = "No recent fundamental news found.", "⚪ No Source"

    from stock_data import load_settings
    settings = load_settings()
    # The profit change that counts as the quarter's (small) signal; the prompt
    # states the same number score_sentiment applies.
    # ...and the bars at which the quarter decides when nothing looks ahead.
    threshold, alone_up, alone_down = _thresholds(settings)
    prompt = build_sentiment_prompt(company_name, ticker, news_text, threshold, alone_up, alone_down)

    def _pending_fallback(reason, used_model="Error"):
        return {
            "earnings_summary": "N/A",
            "future_guidance": "N/A",
            "analyst_coverage": "N/A",
            "earnings_report_date": None,
            "eps_value": None,
            "guidance_change": None,
            "analyst_action": None,
            "outlook_tone": None,
            "outlook_quote": None,
            "analyst_firm": None,
            "profit_metric": None,
            "profit_yoy_pct": None,
            "revenue_yoy_pct": None,
            "results_vs_estimate": None,
            "guidance_vs_consensus": None,
            "guidance_consensus_quote": None,
            "sentiment": "Unknown",
            "reasoning": f"Analysis pending -- {reason}",
            "targeted_retry": None,
            "as_of": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "news_source": news_source or "⚪ Unknown",
            "model_used": used_model,
        }

    def _finalize(data, model_used):
        # Guarantee the structured evidence keys exist on every fresh response.
        # _has_hard_evidence selects its branch by testing whether these keys
        # are PRESENT, and JSON mode does not guarantee the model emits fields
        # it considers null -- so an omitted key silently drops a brand-new
        # view onto the LEGACY free-text branch, where soft prose counts as
        # hard evidence and an unsupported Positive escapes both the PARTIAL
        # and NO_EVIDENCE guards. Caught live on an India ticker whose
        # future_guidance ("Management targets 40-50% CAGR over the next 4-5
        # years") is exactly the kind of aspiration that branch would accept.
        # The legacy branch must only ever serve genuinely pre-schema records.
        for key in ("earnings_report_date", "eps_value", "guidance_change", "analyst_action"):
            data.setdefault(key, None)
        _normalize_outlook(data)
        _normalize_consensus(data)
        _normalize_analyst(data)
        _normalize_results(data)
        data["as_of"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        data["news_used"] = news_text
        data["news_source"] = news_source or "⚪ Unknown"
        data["model_used"] = model_used
        real_date, window_days = _report_and_window()
        data["quarter_verified"] = _check_quarter_freshness(data.get("earnings_report_date"), real_date, market, ticker,
                                                            window_days=window_days)
        data["real_earnings_date"] = real_date.isoformat() if real_date else None
        data["search_window_days"] = window_days

        # The verdict is decided here (score_sentiment); the model's own label
        # is kept beside it for comparison and audit. Yahoo's year-on-year
        # figures fill in when the news reported the quarter (a non-placeholder
        # earnings summary) but gave no comparison, and only for the quarter
        # announced on the report date.
        data["model_sentiment"] = data.get("sentiment")
        data["profit_yoy_source"] = "news" if data.get("profit_yoy_pct") is not None else None
        data["revenue_yoy_source"] = "news" if data.get("revenue_yoy_pct") is not None else None
        needs_yahoo = data["profit_yoy_source"] is None or data["revenue_yoy_source"] is None
        if needs_yahoo and not _field_is_placeholder(data.get("earnings_summary")):
            try:
                cited = datetime.strptime(str(data.get("earnings_report_date") or ""), "%Y-%m-%d").date()
            except ValueError:
                cited = None
            yahoo = _yahoo_results_yoy(row_data, cited or real_date) or {}
            if data["profit_yoy_source"] is None and yahoo.get("profit"):
                data["profit_yoy_pct"], data["profit_yoy_source"], data["profit_metric"] = yahoo["profit"]
            if data["revenue_yoy_source"] is None and yahoo.get("revenue"):
                data["revenue_yoy_pct"], data["revenue_yoy_source"] = yahoo["revenue"]
        data["sentiment"], data["sentiment_drivers"] = score_sentiment(data, threshold, alone_up, alone_down)
        return data

    # The chain and thinking budget saved in the sidebar's Settings · Models (model_settings, "F3"),
    # else the old settings keys, else the default.
    model_cfg = model_settings.resolve("F3", settings)
    # The first model of the chain as it RUNS (3.8 Flash left out while the Settings · Models switch is on),
    # so an answer from it is not labelled "(Fallback)".
    model = model_settings.effective_chain(model_cfg["chain"], settings)[0]["model"]
    budget = model_cfg["budget"]
    reasoning_tiers = model_settings.tiers("F3", settings)

    if not model.startswith("models/"):
        model = f"models/{model}"

    def _config_for(m):
        kwargs = {"response_mime_type": "application/json"}
        # Gemma models reject a thinking config.
        if "gemma" not in m:
            if isinstance(budget, str):
                kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=budget)
            else:
                kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=budget)
        return types.GenerateContentConfig(**kwargs)

    # The good model, the good model again after a short backoff, then Gemma.
    # The middle tier is new: this used to drop to the fallback on the FIRST
    # exception, so one transient 429 -- the most common failure on a serial
    # ~110-ticker run -- permanently demoted that ticker for the night. The
    # ladder also now stops early on a terminal error (bad key, exhausted
    # quota) instead of burning every tier on something a retry cannot fix.
    data, used = llm_util.run_model_ladder(
        client, prompt,
        reasoning_tiers,
        _config_for, label="sentiment", subject=ticker,
        on_success=lambda resp: normalize_view(llm_util.json_object(_clean_json_text(resp.text))),
    )
    if used is None:
        return _pending_fallback("reasoning ladder exhausted")
    label = model.split("/")[-1] if used == model else f"{used.split('/')[-1]} (Fallback)"
    view = _finalize(data, label)

    # Second, targeted pass for the numbers the broad search missed. Strictly
    # bounded: it runs only when needs_targeted_retry says there is a known
    # earnings announcement with no figures attached to it, costs one search
    # plus (only if that search returns something) one reasoning call, and
    # never recurses. The result is accepted ONLY if it actually produced hard
    # evidence -- otherwise the original view stands, since a second opinion
    # that found nothing new is not a reason to discard the first.
    if settings.get("sentiment_targeted_retry", True) and needs_targeted_retry(view, market, ticker):
        anchor = _anchor_earnings_date(view)
        print(f"  [targeted retry] {ticker}: no hard numbers for the {anchor} report -- re-querying")
        extra = fetch_targeted_earnings_numbers(client, ticker, company_name, market, anchor)
        if extra:
            combined = f"{news_text}\n\n--- TARGETED FOLLOW-UP SEARCH ({anchor} results) ---\n{extra}"
            data2, used2 = llm_util.run_model_ladder(
                client, build_sentiment_prompt(company_name, ticker, combined, threshold, alone_up, alone_down),
                reasoning_tiers,
                _config_for, label="sentiment-retry", subject=ticker,
                on_success=lambda resp: normalize_view(llm_util.json_object(_clean_json_text(resp.text))),
            )
            if used2 is not None and _has_hard_evidence(data2):
                news_text = combined
                news_source = f"{news_source or '⚪ Unknown'} + 🎯 targeted"
                label2 = model.split("/")[-1] if used2 == model else f"{used2.split('/')[-1]} (Fallback)"
                view = _finalize(data2, label2)
                view["targeted_retry"] = "found"
                print(f"  [targeted retry] {ticker}: numbers found -> sentiment={view.get('sentiment')}")
            else:
                view["targeted_retry"] = "no numbers found"
        else:
            view["targeted_retry"] = "search returned nothing"

    # Did the broker really change its rating? Asked once, about the view that is kept.
    news_confirm.check_analyst(client, view, row_data)
    return view


def _search_failed_unknown(view):
    """True if this view was written without news because the news search stage failed.

    "No Source" is written exactly where fetch_fundamental_news exhausted its
    search ladder -- distinct from a successful search that legitimately found
    nothing, which still carries the search model's source label.

    Keyed on the source alone, whatever the label (2026-11-22). It also required
    sentiment == "Unknown", and the reasoning model, given "No recent fundamental
    news found.", sometimes answers "Neutral" -- which then replaced a fresh
    Positive/Negative for the day (refresh_fundamentals._apply_result and
    analyze_single_ticker_sentiment keep the prior only while this is True). A
    targeted follow-up search that found the quarter's numbers
    ("... No Source + 🎯 targeted") is real news, so that view stands.
    """
    source = str((view or {}).get("news_source", ""))
    return "No Source" in source and "targeted" not in source


def _prior_worth_keeping(old_view):
    """True if the previously stored view is valid and not yet stale."""
    if not _is_valid_view(old_view):
        return False
    age = _view_age_days(old_view)
    return age is None or age <= SENTIMENT_STALE_DAYS


def analyze_single_ticker_sentiment(ticker, row_data, api_key, is_retry=True, client=None):
    """Regenerate one ticker's Sentiment view and persist it.

    The single-ticker counterpart to refresh_fundamentals.py's batch loop, so
    the UI's re-analyze buttons can refresh Sentiment alongside Expert Take
    instead of leaving it to the nightly job. Mirrors
    expert_views.analyze_single_ticker.

    `client` lets a CALLER that loops over tickers build one RotatingGeminiClient
    and reuse it. Without it every ticker got a fresh client, which resets the
    retired-key set and the 429 cooldown per ticker -- so a revoked key cost one
    wasted call PER TICKER instead of one per run, a rate-limited key was
    eligible again immediately, and the cached underlying genai.Client (which
    exists because construction is not free) was rebuilt each time. The batch
    scripts never had this; only the dashboard's bulk loop did.

    A failed generation is discarded rather than written: generate_fundamental_view
    falls back to a "pending" stub on error, and persisting that would throw away
    a perfectly good existing view. Returns the stored view, or None if the call
    failed and the previous view was kept.
    """
    client = client or llm_util.make_client(api_key)
    old_view = load_fundamentals().get(ticker)
    view = generate_fundamental_view(client, row_data, is_retry=is_retry)
    if not _is_valid_view(view):
        return None
    if _search_failed_unknown(view) and _prior_worth_keeping(old_view):
        # The search stage came back empty because it FAILED, not because the
        # company has no news -- this path passes is_retry=True, so
        # fetch_fundamental_news swallows its own ladder exhaustion and returns
        # "No recent fundamental news found." instead of raising the requeue
        # signal the batch loop relies on. The model then answers "Unknown",
        # which is a perfectly valid view by _is_valid_view, and writing it
        # replaced a fresh Positive/Negative with Unknown for the rest of the
        # day. The batch path needs the same guard, and has it in
        # refresh_fundamentals._apply_result: its retry queue only covers a
        # first-pass TimeoutError, and its retry pass runs with is_retry=True.
        return None
    # Re-read rather than reusing the copy loaded above: generate_fundamental_view
    # can take minutes, and the nightly refresh writes this same file, so holding
    # a pre-call snapshot across the LLM call and writing it back would silently
    # revert every other ticker the batch job finished in the meantime.
    all_views = load_fundamentals()
    all_views[ticker] = view
    save_fundamentals(all_views)
    return view
