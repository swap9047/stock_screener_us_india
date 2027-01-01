"""
AI Stock Expert View Engine. The reasoning model is settings-driven
(`expert_reasoning_model`, default gemini-3.5-flash-lite) with a Gemma ladder
behind it -- see generate_expert_view; this line used to name a hardcoded model
the code has never called.
Evaluates rich quantitative indicators, trend rules, active alert conditions,
and free web news catalysts to produce actionable investor takes.
"""

import os
import re
from datetime import date, datetime, timedelta, timezone

import llm_util
import model_settings
import news_confirm
from news_summary import market_window_date

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
EXPERT_VIEWS_FILE = os.path.join(SCRIPT_DIR, "expert_views.json")

# Shared with news_summary and fundamentals_eval -- see llm_util.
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
# Last rung of the REASONING ladder (see generate_expert_view).
REASONING_FALLBACK_MODEL = "models/gemma-4-26b-a4b-it"
SEARCH_SOURCE_LABELS = {SEARCH_MODEL: "🔍 Gemma-4-26B (Google Search)"}
# There is no fallback MODEL any more, deliberately. This used to end on
# models/gemma-4-31b-it, which answered 0 of ~63 calls across four runs on
# 2026-09-17/18 (overwhelmingly 500 INTERNAL) while 26b answered ~83% -- a second
# Gemma on the same backend was never an independent failure domain. The ladder is
# three attempts on SEARCH_MODEL instead, each on a different API key
# (llm_util.same_model_tiers + RotatingGeminiClient._pick's `avoid`).


def fetch_gemma_expert_news(client, ticker, market, company_name, is_retry=False):
    """Fetches news specifically for Expert Views: a grounded search on
    three attempts on SEARCH_MODEL, each on a different API key
    (llm_util.same_model_tiers). There is no second model: see the note above the
    constants for why the 31b rung was dropped rather than kept as insurance.

    This was a hand-rolled two-rung loop (26b, then 31b) with no same-model
    retry, so a single transient 429/503 -- the likeliest failure on a ~110-call
    serial run -- demoted the search to the weaker model. On exhaustion it raises
    TimeoutError so the caller's retry queue picks the ticker up later; on the
    retry pass (is_retry) it settles for "no news" instead."""
    from stock_data import get_exchange_label

    # Exchange-local, not UTC. This workflow fires at 03:00/04:00 UTC, which is
    # 23:00 ET the PREVIOUS day, so a UTC date ran one day ahead of the US
    # session being analysed: a run at 2026-08-14 23:33 ET asked for news
    # "between 2026-08-14 and 2026-08-15", dropping Aug 13 entirely and
    # requesting a New York date that had not happened yet. A US ticker's stored
    # news_used from that run contains items dated August 15. India was fine
    # either way (03:00 UTC = 08:30 IST), which is why only US tickers drifted.
    as_of_date = market_window_date(market, [ticker])
    cutoff_date = (datetime.strptime(as_of_date, "%Y-%m-%d")
                   - timedelta(days=EXPERT_NEWS_WINDOW_DAYS)).strftime("%Y-%m-%d")
    exchange = get_exchange_label(market, ticker)

    bare = ticker.rsplit(".", 1)[0] if ticker.endswith(".NS") or ticker.endswith(".BO") else ticker
    name = f"{company_name} ({bare})" if company_name and company_name != ticker else bare

    # 14 days, not 24 hours (owner, 2026-10-04): the job runs nightly, so a
    # 24-hour window dropped a regulator's action the night after it happened,
    # and on 2026-10-04 it found anything at all for 56 of 124 tickers, mostly
    # upcoming dates. Results, guidance and analyst ratings are left out: the
    # Sentiment job searches back to each company's last results for those, and
    # counting them here too would count them twice.
    categories = "; ".join(NEWS_RISK_CATEGORIES)
    prompt = (
        f"You are a financial news researcher. For the {exchange} stock {name}, today is {as_of_date}. "
        f"Report MATERIAL company news published in the last {EXPERT_NEWS_WINDOW_DAYS} days "
        f"(between {cutoff_date} and {as_of_date}): orders and contracts won or lost, mergers and "
        f"acquisitions, product launches or approvals, capacity additions, and especially material events -- "
        f"negative: {categories}; positive: {'; '.join(NEWS_UPSIDE_CATEGORIES)}. "
        "For an order or contract, give its value. "
        "Do not report quarterly results, guidance or analyst ratings; those are covered elsewhere. "
        f"Separately, list scheduled EVENTS in the next 7 days (results date, AGM, record dates). "
        "List items NEWEST FIRST with the exact date of each, and be extremely concise. "
        # The search model refused ~1 in 60 runs because the dates lie past
        # its training data. They are real; it is meant to search, not recall.
        "These dates are real and current: search the web for them, and do not refuse because of "
        "a training cutoff. If there is no material news, output nothing."
    )
    
    check = llm_util.SearchReplyCheck()

    def _searched(resp):
        # A refusal is not an answer: raise, and the ladder retries on the next
        # attempt (another key). An ordinary error is retryable (is_retryable).
        if search_refused(getattr(resp, "text", "")):
            raise ValueError("search refused: answered from its training cutoff instead of searching")
        # Tool-call text is a failed try; "nothing" without a search gets one more try (owner, 2026-11-15).
        return check(resp)

    from stock_data import load_settings
    settings = load_settings()
    # Per model (2026-11-22): a Gemini backup in E1's chain gets a small thinking budget, Gemma none.
    search_budget = model_settings.search_budget("E1", settings)
    resp, used = llm_util.run_model_ladder(
        client, prompt, model_settings.tiers("E1", settings),
        lambda m: model_settings.search_config(m, search_budget), label="expert-search", subject=ticker,
        timeout=llm_util.SEARCH_TIMEOUT_SECONDS, on_success=_searched,
    )
    if used is not None:
        text = (resp.text or "").strip()
        if search_found_nothing(text):
            text = ""
        return (text or "No recent news found."), SEARCH_SOURCE_LABELS.get(used) or model_settings.search_source_label(used)
    if not is_retry:
        raise TimeoutError("Search timed out. Add to retry queue.")
    print(f"  [expert search final fallback] {ticker} -> No source available")
    return "No recent news found.", "⚪ No Source"


def _atomic_write_json(path, data):
    """Delegates to stock_data.atomic_write_json -- this used to be a private
    copy in each of the three store modules."""
    from stock_data import atomic_write_json
    atomic_write_json(path, data)


def load_expert_views():
    """The stored AI views, keyed by ticker.

    Raises json_store.DataFileError when the file EXISTS but will not parse; a
    missing file is still {} (nothing has been generated yet, which is normal).

    It used to swallow every exception and return {}. The refresh loops do
    `store = load_*(); store[tk] = view; save_*(store)`, so one unreadable byte
    turned into a store containing only the tickers that run happened to reach --
    and commit-data pushed that to the data repo. Loud beats a silent wipe of
    work that costs hours of API time to regenerate.
    """
    from json_store import read_json_strict
    return read_json_strict(EXPERT_VIEWS_FILE, {})


def save_expert_views(data):
    _atomic_write_json(EXPERT_VIEWS_FILE, data)


def stale_view_fallback(reason):
    """Full-schema 'HOLD/pending' view for a prior verdict that's gone stale
    (regeneration has failed for more than EXPERT_STALE_DAYS). Mirrors
    fundamentals_eval._unknown_fallback so a stuck pipeline stops silently
    displaying an unverified old ACCUMULATE/CAUTION call as current."""
    return {
        "verdict": "HOLD",
        "headline": f"Analysis pending -- {reason}",
        "technical_summary": "Technical data available in table.",
        "catalyst_summary": "N/A",
        "actionable_take": "Review technical indicators in table.",
        "as_of": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "news_used": "",
        "news_source": "⚪ Unknown",
        "model_used": "Error",
    }


def normalize_view(data):
    """Tidy the model's verdict before it is validated: " accumulate " is the
    same answer as "ACCUMULATE". _is_valid_view matches the three verdicts
    exactly, so a case or whitespace slip used to discard a complete analysis
    and keep the ticker Pending. Anything that is not a dict is returned
    untouched -- the ladder rejects that shape (llm_util.json_object)."""
    if isinstance(data, dict) and isinstance(data.get("verdict"), str):
        data["verdict"] = data["verdict"].strip().upper()
    for key, flag, categories in _NEWS_EVENT_KINDS:
        if isinstance(data, dict) and key in data:
            r = data.get(key) if isinstance(data.get(key), dict) else {}
            cat = str(r.get("category") or "").strip().lower()
            # The listed name, exact or shortened ("fraud or accounting"): a
            # model that trims a category must not silently lose the event.
            category = next((c for c in categories if c == cat), None) or next(
                (c for c in categories if len(cat) >= 6 and (c.startswith(cat) or cat.startswith(c))), None)
            data[key] = {
                flag: r.get(flag) is True,
                "category": category,
                "date": str(r.get("date"))[:10] if _parse_day(r.get("date")) else None,
                "quote": str(r.get("quote") or "").strip() or None,
            }
    return data


def _is_valid_view(view):
    """Returns True if a view is a real successful analysis (not a 429/error fallback)."""
    if not view:
        return False
    verdict = view.get("verdict")
    if verdict not in ("ACCUMULATE", "HOLD", "CAUTION"):
        return False
    # Test the sentinel this module writes, not the model's own prose. The old
    # check scanned the headline for "429"/"error"/"analysis pending", so a
    # genuine analysis headlined "Breakout above 429 confirms the uptrend" or
    # "Margin pressure from execution errors" was discarded, the prior view was
    # kept, a failure was counted, and the UI showed the ticker as Pending --
    # with a complete analysis sitting unused in the JSON.
    if view.get("model_used") == "Error":
        return False
    if str(view.get("headline") or "").startswith("Analysis pending -- "):
        return False
    return True


# Sentinels the Expert Take search stage writes when it found nothing. An empty
# news_used means the same thing. Shared so the dashboard's enrichment, its cell
# tooltip and the headless alert rows agree on "no news behind this verdict".
EXPERT_NO_NEWS_MARKERS = ("no recent news found", "no news found", "no material news found", "nothing")

# The search model often says "nothing" in a sentence, or refuses outright
# because the requested dates lie past its training data ("I cannot access news
# from the future (October 2026)"). On 2026-10-04, 21 of the 56 stored write-ups
# counted as "news found" were one or the other, so Expert News? said Yes for
# about 60% more tickers than had any news. Matched near the start only: real
# news can mention "no impact" further in.
_REFUSAL_RE = re.compile(
    r"(do not|don't|cannot|can't|unable to) (have )?(access|provide|browse|retrieve|search)"
    r"|from the future|future dates?\b|knowledge cutoff|training data", re.I)
_NOTHING_RE = re.compile(
    r"\bno (material|recent|relevant|significant|new) (news|updates|announcements|items)"
    r"|nothing (is |was )?(reported|found|to report)|outputting nothing"
    r"|there (is|was|were|are) no (material |recent )?news", re.I)


def search_refused(text):
    """True when the search reply is a refusal, not a search: worth a retry."""
    return bool(_REFUSAL_RE.search(str(text or "")[:400]))


def search_found_nothing(text):
    """True when a search reply carries no news: empty, a no-news marker, a
    refusal, or "nothing found" said in a sentence."""
    t = str(text or "").strip()
    low = t.lower().lstrip("<!-* ").rstrip(".")
    if not low or any(low.startswith(m) for m in EXPERT_NO_NEWS_MARKERS):
        return True
    return search_refused(t) or bool(_NOTHING_RE.search(t[:300]))


def expert_view_has_news(view):
    """The "Expert News?" column: did the verdict have any news behind it --
    the 24-hour search (news_used) OR this quarter's checked fundamentals
    (section 4 of the prompt, recorded as quarter_facts_used). Counting only
    the 24-hour search would call a verdict built on last month's results and
    raised guidance "technicals-only"; in a 2026-09-26 trial 5 of 12 read "No"
    that way while their catalyst summaries cited the quarter's numbers."""
    view = view or {}
    if view.get("quarter_facts_used"):
        return True
    return not search_found_nothing(view.get("news_used"))


# --- The verdict: decided in code from the columns (owner, 2026-10-04) ------------
#
# The model's own verdict matched a rule over the existing columns for 97-100
# of 124 tickers, and most of the rest re-weighed those same columns or cited a
# past EPS miss that the forward-looking Sentiment rule deliberately ignores.
# So the columns decide, live (it cannot disagree with the table, the filters,
# the alerts or Claude chat), and the AI explains it and reports the news.
#
# Stage x TA Rules since 2026-11-01 (owner: "stage and ta should suffice"). The rest rests on six
# years of weekly closes for the watchlist stocks. "Beat" is the share of cases ahead of the
# typical watchlist stock of the same market 13 weeks later (the typical stock is 50%):
#   - S1 turning beat it 48% of the time and an S4 stock with TA turning up 41%: a Hold and a
#     Caution since 2026-12-27.
#   - an S2 stock TA Rules does not warn on, 54%: an Accumulate, all of them, since 2026-12-28
#     (owner). For the two days before, only a strong one was (weekly RS above 10 and no more
#     than 15% under the 52-week high): those did 57%, the ones held back 52%. The owner chose
#     the simpler rule knowing that; strength stays in the reasons, as context, and in
#     Conviction.
#   - S1 did 47%, S3 45%, S4 44%.
# Limits of that test: the stocks were today's list (it leans to past winners), Stage was
# estimated from prices (poorly for S1), and the S4 weakness showed at 13 weeks, not at 4.
# The labels (owner, 2026-12-28) say what to do. In S2 the 10W EMA alone picks one: "Add"
# from 1% below the line to 4% above it, "Wait for retracement" further up, "Wait for
# strength" further below. Until then distance could turn the verdict itself into a Hold, and
# that made most of its flips (39% of Accumulates lasted a day).
# An Add ran from the line itself to 5% above it until 2027-01-01 (owner: "make add range from
# -1 to 4%", replacing a first -1.5% to 5%). The edges are the owner's choice, not a
# finding. A quick test the same day (two years of weekly closes, 88 stocks on today's lists,
# Stage estimated from prices): over the next 13 weeks S2 stocks up to 1% below the line beat
# the typical stock 62% of the time, those from it to 4% above 51% and those 4-5% above 66%;
# over 4 weeks 60%, 56% and 56%. A stock's weeks overlap, so gaps like these can be chance.
# Inside a Stage, TA Rules' readings other than its two warnings and the breakout told nothing
# further.
# Tested top to bottom, first match wins:
#
#   no Stage / Unknown          PENDING (no stand-in: a late upload is flagged
#                               instead, stage_analysis.late_upload_notice)
#   S1 + Bullish Signal         ACCUMULATE · Add (base breakout)
#   S1 + Stage Mom up           HOLD · Wait for breakout, a base turning: wait for S2 or a breakout, whatever
#                               TA says (in a base the price is often still under its 40W
#                               when momentum turns). It was an early ACCUMULATE from
#                               2026-11-01. "Up" is Accelerating or Recovering
#   TA Exit / Be Cautious       CAUTION (broke the 40W or support / the 20W)
#   S4                          CAUTION, also with TA at Maintain/Add or a Bullish Signal
#   S1 otherwise                HOLD · Wait for breakout
#   S3                          HOLD · Don't add
#   S2                          ACCUMULATE, by the live close against the 10W EMA:
#                                 EXPERT_10W_ADD_LOW to _ADD_PCT        · Add
#                                 further above                        · Wait for retracement
#                                 further below                        · Wait for strength
#                               (no 10W EMA or no TA reading on the row is never an Add)
#
# Sentiment, Conviction, weekly RS, the 52-week high, Trend, Tech Uptrend, CE, PEAD, the Stage 2 run
# and the export's RS rank are shown with the reasons as context but never decide, and the export's
# warnings ("Guidance cut", "Distribution warning", ...) are an FYI line (owner,
# 2026-12-19). The 10W distance is the LIVE close against the 10W EMA (last_close vs
# ema10), so it follows the price on screen; TA Rules itself is read on the last completed
# weekly close.
EXPERT_10W_ADD_LOW, EXPERT_10W_ADD_PCT = -1.0, 4.0      # % from the 10W EMA, both ends an Add
STAGES = ("S1 Accumulation", "S2 Advancing", "S3 Distribution", "S4 Decline")
# The dot beside the ticker when you have not set a Flag (app._ticker_cell),
# keyed by the row's expert_take value. It replaced the Signal dot, 2026-10-04.
EXPERT_TAKE_EMOJI = {"Accumulate": "🟢", "Hold": "🟡", "Caution": "🔴", "Pending": "⚪"}
# The full label, best first: the verdict word, then what to do. It is the row's `expert_action` (filters.py holds the
# same list for its pick-lists); `expert_take` stays the word alone, which saved rules and alerts compare with.
_ADD, _WAIT_RETRACE, _WAIT_STRENGTH = "Accumulate · Add", "Accumulate · Wait for retracement", "Accumulate · Wait for strength"
_WAIT_BREAKOUT, _DONT_ADD = "Hold · Wait for breakout", "Hold · Don't add"
EXPERT_ACTIONS = (_ADD, _WAIT_RETRACE, _WAIT_STRENGTH, _WAIT_BREAKOUT, _DONT_ADD, "Caution", "Pending")
NO_STAGE_REASON = "No Stage Analysis for this stock yet -- upload the weekly CSV"
# Stage Mom (the TheWrap export's momentum phase, 2026-12-19) turning up: it counts only in S1.
_MOM_UP = ("Accelerating", "Recovering")
# The TA Rules readings that are not a warning. An S2 stock with none of them (too little history) is never an Add.
_TA_CLEAR = ("Bullish Signal", "Maintain/Add", "Wait/Watch", "Momentum Fading")


def _num(x):
    """x when it is a usable number, else None (a bool or NaN is not one)."""
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) and x == x else None


def distance_to_10w(row):
    """% of the live close above (+) or below (-) the 10-week EMA, or None.
    Rounded to 4 places: 103 / 100 - 1 is 3.0000000000000027% in floating point,
    which put a close exactly 3% from the 10W outside a 3% limit."""
    close, ema = (row or {}).get("last_close"), (row or {}).get("ema10")
    try:
        return round((float(close) / float(ema) - 1) * 100, 4) if close and ema else None
    except (TypeError, ValueError):
        return None


def _ta_reason(row, ta):
    """TA Rules with the flowchart path that decided it, when the row has it."""
    test = ((row.get("ta_rules_detail") or {}).get("decided_by") or {}).get("test")
    why = {"slow": "broke the 40W EMA", "mid": "broke the 20W EMA", "fast": "broke the 10W EMA",
           "support": "broke support", "resistance": "broke resistance"}.get(test)
    return f"TA Rules: {ta or 'n/a'}" + (f" ({why})" if why else "")


def _s2_call(ta, d):
    """(label, why) for an S2 stock not on Exit / Be Cautious: always an Accumulate, and the close against the 10W EMA
    (`d`, distance_to_10w) says what to do. A reading the row lacks never makes an Add."""
    what = "S2 breakout" if ta == "Bullish Signal" else "S2"
    limit, low = f"{EXPERT_10W_ADD_PCT:g}%", f"{-EXPERT_10W_ADD_LOW:g}%"
    if d is None:
        return _WAIT_STRENGTH, f"{what}, distance to the 10W EMA unknown"
    if d < EXPERT_10W_ADD_LOW:
        return _WAIT_STRENGTH, f"{what}, {-d:.1f}% below the 10W EMA: wait for it to get back within {low}"
    if d > EXPERT_10W_ADD_PCT:
        return _WAIT_RETRACE, f"{what}, {d:.1f}% above the 10W EMA: wait for it to come back within {limit}"
    if ta not in _TA_CLEAR:
        return _WAIT_STRENGTH, f"{what}, TA Rules unknown: a warning can't be ruled out"
    return _ADD, f"{what}, {abs(d):.1f}% {'below' if d < 0 else 'above'} the 10W EMA (within {low if d < 0 else limit})"


def _decide(row, sentiment):
    """(label, reasons): the rule above. The verdict is the label's first word (verdict_word)."""
    row = row or {}
    stage = row.get("stage")
    if stage not in STAGES:
        return "Pending", [NO_STAGE_REASON]
    s, ta, mom = stage[:2], row.get("ta_rules"), row.get("stage_mom")
    d = distance_to_10w(row)
    reasons = [f"Stage: {stage}", _ta_reason(row, ta)]
    if s == "S1" and ta == "Bullish Signal":
        label, why = _ADD, "S1 base breakout"
    elif s == "S1" and mom in _MOM_UP:
        label, why = _WAIT_BREAKOUT, f"S1 base turning (Stage Mom {mom}): wait for Stage 2 or a breakout"
    elif ta in ("Exit", "Be Cautious"):
        label, why = "Caution", ("Exit signal" if ta == "Exit" else "Trend cracking") + f" in {s}"
    elif s == "S4":
        label, why = "Caution", ("S4 with TA turning up: still a decline, not a buy"
                                 if ta in ("Maintain/Add", "Bullish Signal") else "S4 decline")
    elif s == "S1":
        label, why = _WAIT_BREAKOUT, "S1 basing"
    elif s == "S3":
        label, why = _DONT_ADD, "S3 topping: don't add"
    else:
        label, why = _s2_call(ta, d)
    if d is not None and "10W" not in why:
        reasons.append(f"10W EMA distance: {d:+.1f}%")
    context = [f"Stage Mom {mom or 'n/a'}", f"Sentiment {sentiment or 'Unknown'}"]
    # Conviction (owner, 2026-11-29) beside Sentiment, as context only: stock_data.apply_view_fields_to_rows and
    # publish_market attach it before the verdict; a row without it (a live lookup, the nightly prompt's row) omits it.
    if row.get("conviction"):
        context.append(f"Conviction {row['conviction']}")
    if row.get("weeks_in_stage") is not None:
        context.append(f"In {s} for {row['weeks_in_stage']}w")
    context += [f"CE {row.get('cheat_entry') or 'n/a'}", f"PEAD {row.get('pead') or 'n/a'}"]
    # Strength: it decided S2 for two days and is context again (owner, 2026-12-28), so a weak Add can be seen for one.
    rs, off = _num(row.get("rs_weekly")), _num(row.get("week52_distance"))
    context += [f"Weekly RS {rs:+.1f}"] if rs is not None else []
    context += [f"{off:.1f}% under the 52W high"] if off is not None else []
    # The TheWrap export's own readings (2026-12-19), each only when the row has it.
    if row.get("wrap_s2_status"):
        weeks = row.get("stage_weeks")
        context.append(f"S2 run {row['wrap_s2_status']}" + (f" ({weeks}w)" if weeks is not None else ""))
    if row.get("wrap_rs_rank") is not None:
        context.append(f"Wrap RS rank {row['wrap_rs_rank']:g}" + (f" ({row['wrap_rs_band']})" if row.get("wrap_rs_band") else ""))
    out = [why] + reasons + ["Context, not counted: " + " · ".join(context)]
    warnings = [w for w in (row.get("wrap_warnings") or []) if isinstance(w, str) and w.strip()]
    if warnings:
        out.append("FYI, not counted: " + "; ".join(warnings))
    return label, out


def verdict_word(label):
    """The verdict in a label: "Accumulate · Wait for strength" -> "Accumulate"."""
    return label.split(" · ")[0]


def decide_expert_verdict(row, sentiment=None):
    """(verdict, reasons) from the row's Stage and TA Rules, with the 10W distance for the label (and Stage
    Mom in S1) -- see the rule above; the full label is expert_take_for_row's. `sentiment` is accepted for the
    callers' signature and shown as context, never counted."""
    label, reasons = _decide(row, sentiment)
    return verdict_word(label).upper(), reasons


# --- The news step: FYI only (owner, 2026-11-01) --------------------------------
# A material negative event from the last 14 days is reported with the verdict --
# the hover, the write-up, Claude chat -- but never changes it. From 2026-10-04 to
# 2026-11-01 it lowered the verdict one step; the owner wants the verdict to be
# Stage and TA Rules alone. Results, guidance and ratings are not news here.
EXPERT_NEWS_WINDOW_DAYS = 14
NEWS_RISK_CATEGORIES = (
    "fraud or accounting irregularities",
    "regulatory or legal action",
    "lost major contract or customer",
    "management or auditor exit",
    "dilution or a large capital raise",
    "promoter or insider selling or pledging",
    "plant or operations disruption",
    "accident, fire or safety incident",
    "debt default or credit-rating downgrade",
)
# A material POSITIVE event (owner, 2026-11-29): the search always asked for orders won, approvals and acquisitions,
# but only the negative side was kept. Recorded the same way (dated, quoted, one of these), shown with the write-up
# and counted by Sentiment (fundamentals_eval.sentiment_for_row, +/-1 while active) -- never by the verdict.
NEWS_UPSIDE_CATEGORIES = (
    "very large order or contract win",
    "major capacity expansion or new plant commissioned",
    "key regulatory or product approval",
    "transformative acquisition or partnership",
    "credit-rating upgrade or major debt reduction",
)


# A credit-rating downgrade is remembered for as long as an export's rating-change scan runs (90 days), so a scan that
# calls the same change an upgrade is not counted once the event has left the 14-day window (owner, 2026-12-27: the
# export listed a stock as upgraded eight days after its agency cut it a notch). Kept under its own key, since a newer
# risk of another kind replaces `news_risk`. It counts nothing by itself (fundamentals_eval._rating_signals).
RATING_DOWNGRADE_CATEGORY = "debt default or credit-rating downgrade"
RATING_MEMORY_DAYS = 90


def _parse_day(value):
    try:
        return date.fromisoformat(str(value)[:10])
    except (TypeError, ValueError):
        return None


def news_risk_active(news_risk, today=None, window=EXPERT_NEWS_WINDOW_DAYS):
    """True when news_risk records a material negative event that is still
    shown as FYI: flagged, in one of NEWS_RISK_CATEGORIES, quoted, and
    dated within the last `window` days (it expires once it would drop out of
    the search window anyway)."""
    return _news_event_active(news_risk, "material_negative", NEWS_RISK_CATEGORIES, today, window)


def news_upside_active(news_upside, today=None, window=EXPERT_NEWS_WINDOW_DAYS):
    """news_risk_active's mirror for a material positive event (NEWS_UPSIDE_CATEGORIES)."""
    return _news_event_active(news_upside, "material_positive", NEWS_UPSIDE_CATEGORIES, today, window)


def rating_downgrade_known(view, today=None):
    """The newest credit-rating downgrade (or default) the news step reported in the last RATING_MEMORY_DAYS, from the
    view's current risk or the one it remembers; None when there is none, or it was found to be none (news_confirm)."""
    found = [e for e in ((view or {}).get("news_risk"), (view or {}).get("rating_downgrade"))
             if _news_event_active(e, "material_negative", (RATING_DOWNGRADE_CATEGORY,), today, RATING_MEMORY_DAYS)
             and e.get("check") != news_confirm.WRONG]
    return max(found, key=lambda e: str(e["date"])[:10]) if found else None


def _news_event_active(event, flag, categories, today=None, window=EXPERT_NEWS_WINDOW_DAYS):
    r = event or {}
    if r.get(flag) is not True or r.get("category") not in categories:
        return False
    if not str(r.get("quote") or "").strip():
        return False
    day = _parse_day(r.get("date"))
    today = today or datetime.now(timezone.utc).date()
    return day is not None and 0 <= (today - day).days <= window


def expert_take_for_row(row, view, sentiment=None, today=None):
    """The Expert Take shown and filtered on: the columns' verdict, with an
    active news risk from the stored write-up attached as FYI (news_noted /
    news_risk) -- it never changes the verdict (owner, 2026-11-01). Computed
    LIVE, so it follows the columns on screen. news_lowered is always False; the
    key stays for callers. Returns {"verdict", "label", "base", "reasons",
    "news_lowered", "news_noted", "news_risk"}: `verdict` is the word (ACCUMULATE), `label` what the cell
    shows ("Accumulate · Wait for strength", one of EXPERT_ACTIONS)."""
    row = row or {}
    sentiment = row.get("sentiment") if sentiment is None else sentiment
    label, reasons = _decide(row, sentiment)
    base = verdict_word(label).upper()
    risk = (view or {}).get("news_risk")
    active = base != "PENDING" and news_risk_active(risk, today)
    return {"verdict": base, "label": label, "base": base, "reasons": reasons,
            "news_lowered": False, "news_noted": active, "news_risk": risk if active else None}


def attach_expert_take(row, view):
    """Put the live verdict on a row: `expert_take` (the word) and `expert_action` (the full label). The one place
    that does it, for the app, the jobs, the publish and the live lookups, so neither is ever set without the other.
    Returns the row."""
    label = expert_take_for_row(row, view)["label"]
    row["expert_take"], row["expert_action"] = verdict_word(label), label
    return row


def is_pending_view(view):
    """True if a record EXISTS but is a failure/pending placeholder rather than
    a real analysis.

    Both _pending_fallback and stale_view_fallback write verdict "HOLD" (there
    is no "pending" member of the verdict vocabulary), so every consumer that
    branched on the verdict string alone rendered those records as a confident
    Hold -- the UI's own "Failed (Retry)" badge was unreachable for exactly the
    records it was written for. One predicate, used by the badge, the row
    field and the dropdown filter, is what keeps those three agreeing.

    Distinct from `not _is_valid_view(view)`, which is also true for a ticker
    that has never been analysed at all -- that one is "Pending", this one is
    "Failed".
    """
    return bool(view) and not _is_valid_view(view)


# 5, not 4, since 2026-11-26: full runs are Wednesday and Saturday 21:00 ET (refresh_expert_views.FULL_RUN_WEEKDAYS),
# so a write-up is up to ~4 days old when the next full run replaces it.
EXPERT_STALE_DAYS = 5

def _view_age_days(view):
    """Age of a view in days, or None if as_of is missing/unparseable.

    This is a pipeline-health circuit breaker, not a "has the market moved
    on" freshness check: as_of is refreshed every time generation succeeds
    (even if the verdict is unchanged), so a healthy nightly run keeps this
    at ~0 regardless of how long the same verdict has held. It only climbs
    past EXPERT_STALE_DAYS when regeneration has been failing for several
    consecutive nights, at which point the stale verdict should stop being
    displayed as current."""
    as_of = (view or {}).get("as_of")
    if not as_of:
        return None
    try:
        ts = datetime.fromisoformat(as_of.replace(" ", "T", 1))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - ts).total_seconds() / 86400
    except Exception:
        return None


# The verdict rule and the news step, in words. Module constants because the
# prompt AND the copy-for-AI payload in app.py quote them -- two copies would
# drift the moment the rule is tuned. Kept in step with decide_expert_verdict
# and news_risk_active (checks/test_expert_take_100426.py).
VERDICT_RULES = """HOW THE VERDICT IS DECIDED (in code, from Stage Analysis and the TA Rules flowchart -- not by the model). First match wins:
- No Stage: PENDING.
- S1 with a Bullish Signal (a base breakout): ACCUMULATE, "Add".
- S1 with Stage Mom Accelerating or Recovering (a base turning): HOLD, "Wait for breakout" (or for Stage 2), whatever TA Rules says.
- TA Rules Exit (weekly close more than 3% under the 40W EMA, or a broken support in a base) or Be Cautious (under the 20W): CAUTION.
- S4: CAUTION, even with TA Rules turning up (Maintain/Add or a Bullish Signal).
- S1 otherwise: HOLD, "Wait for breakout". S3: HOLD, "Don't add" (it is topping).
- S2: ACCUMULATE. The label says what to do, by the live close against the 10W EMA: "Add" from 1% below the 10W EMA up to 4% above it, "Wait for retracement" further above (stretched), "Wait for strength" further below.
Stage Mom outside S1, Sentiment, Trend, Tech Uptrend, CE, PEAD, weekly RS, the 52-week high, the Stage 2 run, the export's RS rank and its warnings (e.g. a guidance cut) are context for the write-up, not inputs."""

NEWS_RISK_RULES = f"""THE NEWS FYI: the model reads the last {EXPERT_NEWS_WINDOW_DAYS} days of material company news and reports a dated, quoted NEGATIVE event in one of these categories: {"; ".join(NEWS_RISK_CATEGORIES)}. It is shown next to the verdict until it is more than {EXPERT_NEWS_WINDOW_DAYS} days old and never changes the verdict. Quarterly results, guidance and analyst ratings are not news here -- Sentiment covers those."""
NEWS_UPSIDE_RULES = f"""THE NEWS UPSIDE: the same {EXPERT_NEWS_WINDOW_DAYS} days of news, for a dated, quoted, material POSITIVE event in one of these categories: {"; ".join(NEWS_UPSIDE_CATEGORIES)}. "Material" means large for this company (an order that is a meaningful share of a year's revenue, not a routine one). It never changes the verdict; Sentiment counts it while it is under {EXPERT_NEWS_WINDOW_DAYS} days old."""
# (key in the view, its flag, its categories): normalize_view and the carry-over treat both events alike.
_NEWS_EVENT_KINDS = (("news_risk", "material_negative", NEWS_RISK_CATEGORIES),
                     ("news_upside", "material_positive", NEWS_UPSIDE_CATEGORIES))


def _fmt(v, suffix="", digits=1):
    """A metric for the prompt: rounded, with a unit, or "N/A"."""
    if v is None or v == "":
        return "N/A"
    try:
        return f"{float(v):,.{digits}f}{suffix}"
    except (TypeError, ValueError):
        return str(v)


def _ta_rules_text(row_data):
    """One line on the TA Rules column: the verdict and the flowchart node that
    decided it, as of the last completed week."""
    verdict = row_data.get("ta_rules")
    d = row_data.get("ta_rules_detail") or {}
    if not verdict or not d:
        return "N/A (not enough completed weekly history)"
    fast, mid, slow = d.get("periods") or (10, 20, 40)
    path = (f"EMAs converging ({d.get('spread_pct')}% spread)" if d.get("converging")
            else f"EMAs not converging ({d.get('spread_pct')}% spread)")
    test = (d.get("decided_by") or {}).get("test")
    decided = {"slow": f"broke the {slow}W EMA", "mid": f"broke the {mid}W EMA", "fast": f"broke the {fast}W EMA",
               "support": "broke a support zone", "resistance": "broke a resistance zone"}.get(test, "no line broken")
    return f"{verdict} (week ending {d.get('week', '?')}: {path}, {decided}; a break = weekly close {d.get('break_pct')}% past the line)"


def _quarter_fundamentals_text(view):
    """Section 4 of the prompt: the Sentiment pipeline's checked facts for the
    current quarter -- EPS, guidance, management outlook, named-firm analyst
    actions -- found by its own search, which reaches back to the company's last
    reported results (fundamentals_eval.search_window_for). The Expert Take search looks
    at the last 24 HOURS only, so before this the model never saw a result or
    guidance change older than a day, and 43 of 124 verdicts on 2026-09-26 were
    technicals-only. Sentiment never reads Expert Take, so this adds no loop.

    Facts, not Sentiment's Positive/Negative label: the label would just be
    copied, and the two columns are meant to be read side by side. The same
    guards as the Sentiment cell apply: a stale, unconfirmed-quarter or
    data-less view is withheld, and an analyst action is given only once it
    is confirmed (fundamentals_eval.counted_analyst)."""
    from fundamentals_eval import _validate_sentiment, _field_is_placeholder, counted_analyst
    if view is None:
        return "Not provided for this run -- treat as NO INFORMATION, not as evidence of no news."
    if not view:
        return "None on file for this ticker."
    _sentiment, flag = _validate_sentiment(view)
    if flag in ("STALE", "STALE_QUARTER", "NO_DATA"):
        why = {"STALE": "the analysis is out of date", "STALE_QUARTER": "a newer quarterly report exists that it did not cover",
               "NO_DATA": "no earnings, guidance or analyst facts were found"}[flag]
        return f"Not usable -- {why}. Treat as NO INFORMATION."
    v = view
    lines = []
    if v.get("earnings_report_date"):
        lines.append(f"- Results announced: {v['earnings_report_date']}")
    if not _field_is_placeholder(v.get("earnings_summary")):
        lines.append(f"- Earnings: {v['earnings_summary']}")
    if v.get("eps_value"):
        lines.append(f"- EPS: {v['eps_value']}")
    sales = v.get("revenue_yoy_pct")
    if isinstance(sales, (int, float)) and not isinstance(sales, bool):
        source = " (Yahoo)" if "Yahoo" in str(v.get("revenue_yoy_source") or "") else ""
        lines.append(f"- Sales YoY: {sales:+.0f}%{source}")
    yoy = v.get("profit_yoy_pct")
    if isinstance(yoy, (int, float)) and not isinstance(yoy, bool):
        source = " (Yahoo)" if "Yahoo" in str(v.get("profit_yoy_source") or "") else ""
        lines.append(f"- Profit YoY: {yoy:+.0f}% ({v.get('profit_metric') or 'profit'}){source}")
    if v.get("results_vs_estimate") in ("beat", "miss", "inline"):
        lines.append(f"- Results vs consensus estimates: {v['results_vs_estimate']}")
    if v.get("guidance_vs_consensus") in ("above", "below", "inline"):
        source = f" ({v['guidance_consensus_quote']})" if v.get("guidance_consensus_quote") else ""
        lines.append(f"- Guidance vs consensus: {v['guidance_vs_consensus']}{source}")
    if v.get("guidance_change") or not _field_is_placeholder(v.get("future_guidance")):
        change = f"{v['guidance_change'].upper()} -- " if v.get("guidance_change") else ""
        lines.append(f"- Company guidance: {change}{v.get('future_guidance') or ''}".rstrip(" -"))
    if v.get("outlook_tone") and v.get("outlook_quote"):
        lines.append(f"- Management outlook ({v['outlook_tone']}): {v['outlook_quote']}")
    action, firm = counted_analyst(view)
    if action:
        lines.append(f"- Analyst action: {action} by {firm}")
    if not lines:
        return "Nothing specific found since the last reported results."
    return "\n".join(lines) + f"\n(Checked {v.get('as_of', '?')} UTC.)"


def build_expert_prompt(row_data, news_text, active_alerts_text=None, fundamental_view=None):
    # These two used to be hardcoded as "> 3 wks" and ">= 1.4x" in the prompt
    # text below, but both are settings-driven -- and this repo has run
    # tech_uptrend_volume_ratio well below 1.4, so the model was being told Tech
    # Uptrend implied a 1.4x volume expansion when it did not. Both are stated
    # the way stock_data tests them: strictly greater.
    from stock_data import load_settings as _ls
    _s = _ls()
    tu_weeks = _s.get("tech_uptrend_min_vstop_weeks", 3)
    tu_vol = _s.get("tech_uptrend_volume_ratio", 0.3)
    # Periods from Settings, like the table's column labels. The daily averages
    # are SIMPLE moving averages (stock_data: rolling().mean()); the prompt
    # used to call them "Daily EMAs ... DEMA" with the periods hard-coded.
    w_fast, w_mid, w_slow = _s.get("ema_weekly", [10, 20, 40])
    d_fast, d_mid, d_slow = _s.get("ema_daily", [10, 50, 200])
    ticker = row_data.get("ticker", "UNKNOWN")
    company_name = row_data.get("company_name", ticker)
    market = row_data.get("market", "us_invested")
    last_close = row_data.get("last_close", "N/A")
    ema10 = row_data.get("ema10", "N/A")
    ema20 = row_data.get("ema20", "N/A")
    ema40 = row_data.get("ema40", "N/A")
    ema10_daily = row_data.get("ema10_daily", "N/A")
    ema50 = row_data.get("ema50", "N/A")
    ema200 = row_data.get("ema200", "N/A")
    rsi_d = row_data.get("rsi14_daily", "N/A")
    rsi_w = row_data.get("rsi14_weekly", "N/A")
    rsi_m = row_data.get("rsi14_monthly", "N/A")
    rs_d = row_data.get("rs_daily", "N/A")
    rs_w = row_data.get("rs_weekly", "N/A")
    rs_m = row_data.get("rs_monthly", "N/A")
    trend = row_data.get("trend", "N/A")
    trend_rank = row_data.get("trend_rank", "N/A")
    trend_detail = row_data.get("trend_detail") or {}
    # A recent listing has no Trend (it needs ~40 weekly bars). Since 2026-11-01 such
    # a stock still gets a write-up -- the verdict is Stage x TA Rules, not Trend -- so
    # say so in words instead of printing "None (Rank: None)" for the model to misread.
    _neutral = [name for key, name in (("slope_neutral", "slope"), ("ma_neutral", "10W vs 40W"),
                                       ("rs_neutral", "RS")) if trend_detail.get(key)]
    trend_line = (f"{trend} (Rank: {trend_rank}). Price > {w_slow} WEMA: {trend_detail.get('price_above_ma')}, "
                  f"{w_slow} WEMA slope rising: {trend_detail.get('slope_rising')}, {w_fast} > {w_slow} WEMA: "
                  f"{trend_detail.get('ema_aligned')}, RS positive: {trend_detail.get('rs_positive')}"
                  + (f"; too close to call, not voting: {', '.join(_neutral)}" if _neutral else "")
                  if row_data.get("trend") else
                  "N/A (not enough price history yet: a recent listing; context only, not a verdict input)")
    vstop_weekly = row_data.get("vstop_weekly", "N/A")
    vstop_dir = row_data.get("vstop_weekly_direction", "N/A")
    vstop_wks = row_data.get("vstop_weekly_weeks_since_change", "N/A")
    tech_uptrend = "YES" if row_data.get("tech_uptrend") else "NO"
    vol_10d = row_data.get("avg_volume_10d", "N/A")
    vol_100d = row_data.get("avg_volume_100d", "N/A")
    med_10d = row_data.get("median_volume_10d", "N/A")
    med_100d = row_data.get("median_volume_100d", "N/A")
    vol_trend = row_data.get("volume_trend", "N/A")
    net_vol_dir = row_data.get("net_volume_10d_dir", "N/A")
    net_vol_ratio = row_data.get("net_volume_10d_ratio", "N/A")
    h52 = row_data.get("week52_high", "N/A")
    l52 = row_data.get("week52_low", "N/A")
    # Only a flag the user set by hand. Every other flag is ticker_notes'
    # auto-vote, which counts the PREVIOUS Expert Take verdict as one of its
    # four votes -- and section 3 below presents it as the user's own flag. So
    # an ACCUMULATE helped paint the row Green, and the next night the model was
    # told "the user flagged this Green": each verdict propped up the next. On
    # 2026-09-26 none of the 124 flags was manual and 106 cited Expert Take.
    # Notes are left out as well, at the user's request.
    from ticker_notes import MANUAL_FLAG_REASON
    flag = row_data.get("flag") if row_data.get("flag_reason") == MANUAL_FLAG_REASON else None
    flag = flag or "None"
    from stock_data import benchmark_display_for_row
    bench = benchmark_display_for_row(row_data)
    
    from stock_data import exchange_session
    currency = "INR" if exchange_session(ticker) == "INDIA" else "USD"
    data_end = row_data.get("data_end", "N/A")
    fundamentals_text = _quarter_fundamentals_text(fundamental_view)
    has_fundamentals = fundamentals_text.startswith("- ")

    # The verdict is decided in code from the columns (decide_expert_verdict);
    # the model only explains it and reports news risk. Sentiment is the row's
    # guarded label when the caller attached it, else guarded here.
    sentiment = _row_sentiment(row_data, fundamental_view)
    _take = expert_take_for_row(_row_for_write_up(row_data, sentiment), {}, sentiment=sentiment)
    base_verdict, verdict_reasons = f"{_take['verdict']} ({_take['label']})", _take["reasons"]
    tu_detail = (row_data.get("tech_uptrend_detail") or {}).get("passed") or {}
    tu_failed = [k.replace("_", " ") for k, ok in tu_detail.items() if not ok]

    # Flag whether news is genuinely absent
    news_absent = not news_text or news_text.strip().lower() in (
        "no recent news found.", "no recent news found", "", "none"
    )
    if news_absent and not has_fundamentals:
        news_quality_note = (
            f"⚠️ NEWS DATA: ABSENT — no material news was found for this ticker in the last "
            f"{EXPERT_NEWS_WINDOW_DAYS} days, nor fundamentals for this quarter. Say so in the catalyst summary."
        )
    elif news_absent:
        news_quality_note = (f"No material news in the last {EXPERT_NEWS_WINDOW_DAYS} days. "
                             "This quarter's fundamentals are in section 4.")
    else:
        news_quality_note = ""

    # "None" reads to the model as "every rule was checked and none fired" --
    # a positive signal. For the life of this feature no caller passed anything
    # here, so that claim was made on every single analysis without a single
    # rule ever having been evaluated. These three cases are now distinct:
    # text = rules fired, "" = evaluated and none fired, None = not evaluated.
    if active_alerts_text is None:
        alerts_section = ("Not evaluated for this run -- treat as NO INFORMATION about alert "
                          "rules, not as evidence that nothing triggered.")
    elif not str(active_alerts_text).strip():
        alerts_section = "None -- every enabled rule was evaluated for this ticker and none is currently true."
    else:
        alerts_section = str(active_alerts_text)

    prompt = f"""You are an equity analyst writing a short, disciplined note on {company_name} (Ticker: {ticker}) ({market} market)
for a growth-and-momentum investor, from the dashboard's columns, the key levels, this quarter's checked
fundamentals and the last {EXPERT_NEWS_WINDOW_DAYS} days of material news below.

======================================================================
1. THE COLUMNS AND THE VERDICT THEY GIVE
======================================================================
- Trend: {trend_line}
- Tech Uptrend: {tech_uptrend} (Requires VStop uptrend > {tu_weeks} wks, Price > {w_slow} WEMA, median Vol 10D > {tu_vol}x median Vol 100D){f"; failing: {', '.join(tu_failed)}" if tu_failed else ""}
- TA Rules (the weekly EMA flowchart): {_ta_rules_text(row_data)}
- Sentiment (forward-looking, from section 4): {sentiment}
- VERDICT FROM THE COLUMNS: {base_verdict} -- {"; ".join(verdict_reasons)}

{VERDICT_RULES}

======================================================================
1b. KEY LEVELS (for the technical note and the trade plan)
======================================================================
- Data as of: {data_end} (last daily close; prices in {currency}); Last Close: {last_close}
- Weekly EMAs: {w_fast} WEMA={ema10}, {w_mid} WEMA={ema20}, {w_slow} WEMA={ema40}
- Daily SMAs (Fast/Mid/Slow): {d_fast} DSMA={ema10_daily}, {d_mid} DSMA={ema50}, {d_slow} DSMA={ema200}
- VStop-W: Direction={vstop_dir}, Stop Level={vstop_weekly}, Weeks Held={vstop_wks}
- RSI: Daily={rsi_d}, Weekly={rsi_w}, Monthly={rsi_m}; Mansfield RS (vs {bench}): Daily={rs_d}, Weekly={rs_w}, Monthly={rs_m}
- Volume: median day 10D={med_10d}, 100D={med_100d} (averages {vol_10d} / {vol_100d}); Vol Trend={vol_trend}; Net Volume 10D: {net_vol_dir}, {net_vol_ratio}%
- 52-Week Range: High={h52}, Low={l52}
- Valuation: Trailing P/E={_fmt(row_data.get('trailing_pe'))}, Forward P/E={_fmt(row_data.get('forward_pe'))}, P/B={_fmt(row_data.get('pb_ratio'))}, EV/EBITDA={_fmt(row_data.get('ev_ebitda'))}, ROE={_fmt(row_data.get('roe'), '%')}, ROCE={_fmt(row_data.get('roce'), '%')}
- Latest quarter ({row_data.get('reported_qtr') or 'N/A'}) YoY growth: EPS={_fmt(row_data.get('qtr_eps_growth'), '%')}{' (no comparable year-ago EPS: this is the profit growth)' if row_data.get('qtr_eps_growth_basis') == 'profit' else ''}, Net profit={_fmt(row_data.get('qtr_profit_growth'), '%')}, Revenue={_fmt(row_data.get('qtr_revenue_growth'), '%')} (context only: Sentiment judges the fundamentals)

======================================================================
2. ACTIVE ALERT RULES TRIGGERED
======================================================================
{alerts_section}

======================================================================
3. USER FLAG (set by hand)
======================================================================
- Flag: {flag}

======================================================================
4. THIS QUARTER'S FUNDAMENTALS (results, guidance, analyst actions since the last reported results, checked)
======================================================================
{fundamentals_text}

======================================================================
5. MATERIAL NEWS, LAST {EXPERT_NEWS_WINDOW_DAYS} DAYS, AND EVENTS IN THE NEXT 7 (via Grounded Search)
======================================================================
{news_quality_note}
{news_text}

======================================================================
INSTRUCTIONS
======================================================================
You do not choose the verdict: the columns give {base_verdict}. Your two jobs:

A. NEWS RISK. {NEWS_RISK_RULES}
   Report one in "news_risk" ONLY if section 5 shows a specific, dated negative event of one of those
   categories, and copy the news's own words into "quote". It is shown to the reader as an FYI next to
   the verdict and does NOT change it. Anything else (no such event, or a general worry) is
   "material_negative": false with the other fields null.
   NEWS UPSIDE. {NEWS_UPSIDE_RULES}
   Report one in "news_upside" ONLY if section 5 shows a specific, dated positive event of one of those
   categories that is large for this company, and copy the news's own words into "quote". A routine order,
   an announcement of intent or an upcoming date is not one: "material_positive": false with the other
   fields null.

B. THE NOTE, for the verdict {base_verdict}:
1. A 1-line headline with the key reason.
2. Technical & volume assessment (2-3 sentences), from sections 1 and 1b.
3. Catalyst assessment covering sections 4 and 5 -- if both are empty, say "No material news found;
   verdict based on the columns only."
4. Actionable take (2-3 sentences): entry/add zones, trailing stop levels, or exit triggers from the key
   levels. Follow the label in brackets: for a "Wait", name the level to wait for, not an entry now
   ("Wait for retracement": back within 4% above the 10W EMA; "Wait for strength": back within 1% of the 10W EMA).
   If RSI is overbought, say to add on a pullback rather than chase. Write it as analysis for the
   reader's own research, not as personal investment advice, and do not state certainty about future prices.
Do not argue against the verdict; explain it.

Return ONLY a valid JSON object matching this schema:
{{
  "headline": "Short 1-line summary statement",
  "technical_summary": "Concise technical/volume takeaway",
  "catalyst_summary": "Concise news/catalyst takeaway",
  "actionable_take": "Clear actionable plan for the reader's research",
  "news_risk": {{
    "material_negative": true | false,
    "category": one of the categories listed above, or null,
    "date": "YYYY-MM-DD" or null,
    "quote": "the news's own words, with the source and date" or null
  }},
  "news_upside": {{
    "material_positive": true | false,
    "category": one of the news-upside categories listed above, or null,
    "date": "YYYY-MM-DD" or null,
    "quote": "the news's own words, with the source and date" or null
  }}
}}"""
    return prompt


# Default for generate_expert_view's fundamental_view: read the ticker's view
# from fundamentals.json. None is a different, deliberate value -- "not
# available for this run" -- which section 4 renders as NO INFORMATION.
_LOAD_FUNDAMENTALS = object()


def _row_sentiment(row_data, fundamental_view):
    """The guarded Sentiment label for the write-up: the row's own when the
    caller attached it (the dashboard, the nightly job's rows), else guarded from
    the view. WITHOUT the stock's material news events (2026-11-29 review): those
    are this job's own earlier finding (news_risk / news_upside, counted +/-1 by
    fundamentals_eval._news_events), and a prompt showing a Sentiment lifted by
    them would lean the model toward reporting the same event again -- the same
    reason Expert Take never sees its own previous verdict."""
    row = row_data or {}
    detail = row.get("sentiment_detail") or {}
    news = detail.get("news") or []
    if detail.get("basis") == "export" and news and isinstance(detail.get("points"), (int, float)):
        from fundamentals_eval import SENTIMENT_CUTOFF
        points = detail["points"] - sum(n.get("points") or 0 for n in news)
        return "Positive" if points >= SENTIMENT_CUTOFF else ("Negative" if points <= -SENTIMENT_CUTOFF else "Neutral")
    if row.get("sentiment") is not None:
        return row["sentiment"]
    if not fundamental_view:
        return "Unknown"
    from fundamentals_eval import _validate_sentiment
    return _validate_sentiment(fundamental_view)[0]


def _row_for_write_up(row_data, sentiment):
    """row_data with its Conviction worked out again from `sentiment` (the news-free
    label above), so the verdict's context line in the prompt does not carry the
    news either. Conviction is context only; the verdict is the same either way."""
    row = row_data or {}
    if not row.get("conviction"):
        return row
    from conviction import conviction_for_row
    again = conviction_for_row(dict(row, sentiment=sentiment), None, strength_count=row.get("strength_scans"))
    return dict(row, conviction=again["label"])


def generate_expert_view(client, row_data, news_text=None, news_source=None, active_alerts_text=None, is_retry=False,
                         fundamental_view=_LOAD_FUNDAMENTALS):
    from google.genai import types
    from datetime import datetime, timezone

    ticker = row_data.get("ticker", "UNKNOWN")
    market = row_data.get("market", "us_invested")
    company_name = row_data.get("company_name", ticker)
    if row_data.get("stage") not in STAGES:
        # No Stage Analysis upload for it: the verdict is Pending and needs no
        # write-up, so spend no model calls on it. (Until 2026-11-01 a stock with
        # no Trend was skipped too; Trend is not a verdict input any more, so a
        # recent listing with a Stage gets its write-up.)
        return stale_view_fallback("no Stage Analysis yet")

    if news_text is None:
        try:
            news_text, news_source = fetch_gemma_expert_news(client, ticker, market, company_name, is_retry=is_retry)
        except TimeoutError:
            # Let the requeue signal through -- see the matching comment in
            # fundamentals_eval.generate_fundamental_view. TimeoutError is an
            # OSError is an Exception, so the blanket handler below swallowed
            # the raise at fetch_gemma_expert_news's ladder end, leaving
            # refresh_expert_views' retry_queue permanently empty and its whole
            # retry phase unreachable.
            raise
        except Exception as e:
            print(f"  [expert news fetch failed/timeout] {ticker}: {e} -> Proceeding with technical evaluation only")
            news_text, news_source = "No recent news found.", "⚪ No Source"

    # Section 4 (this quarter's fundamentals). A caller looping over many
    # tickers passes the view it already loaded; anyone else gets it read here,
    # so no call path silently goes without it.
    # A corrupt fundamentals.json must not stop Expert Take: it is the
    # Sentiment job's file, and that job already fails loudly on it.
    if fundamental_view is _LOAD_FUNDAMENTALS:
        from fundamentals_eval import load_fundamentals
        try:
            fundamental_view = load_fundamentals().get(ticker) or {}
        except Exception as e:
            print(f"  [expert] {ticker}: fundamentals.json unreadable ({e}) -> section 4 not provided")
            fundamental_view = None
    prompt = build_expert_prompt(row_data, news_text, active_alerts_text, fundamental_view)

    from stock_data import load_settings
    settings = load_settings()
    # The chain and thinking budget saved in the sidebar's Settings · Models (model_settings, "E2"),
    # else the old settings keys, else the default: each model's attempts, in order.
    model_cfg = model_settings.resolve("E2", settings)
    # The first model of the chain as it RUNS (3.8 Flash left out while the Settings · Models switch is on),
    # so an answer from it is not labelled "(Fallback)".
    model = model_settings.effective_chain(model_cfg["chain"], settings)[0]["model"]
    budget = model_cfg["budget"]

    def _pending_fallback(reason, used_model="Error"):
        # catalyst_summary used to be set to `news_text` -- the raw,
        # unsummarised search output -- so a failed analysis rendered a wall of
        # scraped headlines in the field the UI labels "catalyst summary".
        # news_used is the field that holds raw news, and it was missing here
        # entirely, so any consumer doing view["news_used"] hit a KeyError on
        # exactly the fallback records.
        return {
            "verdict": "HOLD",
            "headline": f"Analysis pending -- {reason}",
            "technical_summary": "Technical data available in table.",
            "catalyst_summary": "N/A",
            "actionable_take": "Review technical indicators in table.",
            "as_of": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "news_used": news_text,
            "news_source": news_source or "⚪ Unknown",
            "model_used": used_model,
        }

    if not model.startswith("models/"):
        model = f"models/{model}"

    def _config_for(m):
        kwargs = {"response_mime_type": "application/json"}
        # Gemma rejects a thinking config.
        if "gemma" not in m:
            if isinstance(budget, str):
                kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=budget)
            else:
                kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=budget)
        return types.GenerateContentConfig(**kwargs)

    # The good model twice (a short backoff between), then Gemma. The middle
    # tier is new: this used to demote on the FIRST exception, so a single
    # transient 429 -- the likeliest failure on a serial ~110-ticker run --
    # permanently dropped that ticker to a weaker model for the night. The
    # ladder also stops early now on a terminal error instead of burning every
    # tier on a bad key or an exhausted quota.
    #
    # The fallback is 26b alone. gemma-4-31b-it used to sit ahead of it, and
    # it answered 0 of ~63 calls on the search side (llm_util.same_model_tiers),
    # so every exhausted primary spent a full call timeout on it first.
    tiers = model_settings.tiers("E2", settings)
    data, used = llm_util.run_model_ladder(
        client, prompt, tiers, _config_for, label="expert", subject=ticker,
        on_success=lambda resp: normalize_view(llm_util.json_object(_clean_json_text(resp.text))),
    )
    if used is not None:
        # The verdict is the columns' (expert_take_for_row; news is FYI only)
        # -- stored with the note so the write-up says which verdict it was
        # written for. The app recomputes it live.
        for _key, _flag, _cats in _NEWS_EVENT_KINDS:
            if _key not in data or search_found_nothing(news_text):
                # No field, or no news found: an event with nothing behind it
                # is the model's imagination, so it is never shown or counted.
                data[_key] = normalize_view({_key: None})[_key]
        # When was it first announced, and is it what it is called? Nothing counts in Sentiment before that is answered.
        news_confirm.check_events(client, data, row_data)
        _sent = _row_sentiment(row_data, fundamental_view)
        take = expert_take_for_row(_row_for_write_up(row_data, _sent), data, sentiment=_sent)
        if take["base"] == "PENDING":
            return _pending_fallback("no Stage Analysis yet")
        data["base_verdict"], data["verdict"] = take["base"], take["verdict"]
        data["verdict_reasons"] = take["reasons"]
        data["as_of"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
        data["news_used"] = news_text
        data["quarter_facts_used"] = _quarter_fundamentals_text(fundamental_view).startswith("- ")
        data["news_source"] = news_source or "⚪ Unknown"
        data["model_used"] = model.split("/")[-1] if used == model else f"{used.split('/')[-1]} (Fallback)"
        return data
    return _pending_fallback("reasoning ladder exhausted")


def carry_news_risk(view, old_view, today=None):
    """Keep last night's still-active news risk -- and news upside (2026-11-29) -- when tonight's write-up has
    none. The search varies a lot night to night (it found anything at all for
    35 of 124 tickers on 2026-10-04), so without this a downgrade flickered off
    the first night the search missed the event, though it was still inside
    the 14-day window. A new active event replaces the old one, unless only the
    old one was confirmed (news_confirm); an expired one
    is dropped. A credit-rating downgrade is also remembered for 90 days under
    "rating_downgrade" (rating_downgrade_known). Returns `view`, updated in place."""
    # Before anything is carried over tonight's own: a cut whose first date turned out to be older than the window.
    cuts = [e for e in (rating_downgrade_known(view, today), rating_downgrade_known(old_view, today)) if e]
    sure = lambda event: (event or {}).get("check") == news_confirm.CONFIRMED
    for key, flag, categories in _NEWS_EVENT_KINDS:
        new, old = (view or {}).get(key), (old_view or {}).get(key)
        if not _news_event_active(old, flag, categories, today):
            continue
        if not _news_event_active(new, flag, categories, today) or (sure(old) and not sure(new)):
            view[key] = {**old, "carried_from": old.get("carried_from") or old_view.get("as_of")}
    if cuts:
        view["rating_downgrade"] = max(cuts, key=lambda e: str(e["date"])[:10])
    return view


def resolve_persisted_view(view, old_view):
    """Which view should actually be stored, given a freshly generated `view`
    and whatever is already on disk. Returns the view to write, or None meaning
    "keep what's there".

    Four cases, in order:
      - fresh view is valid                  -> write it
      - invalid, prior is valid and fresh    -> keep the prior (return None)
      - invalid, prior is valid but stale    -> write an honest pending
                                                placeholder, so a pipeline that
                                                has been failing for days stops
                                                showing an unverified old
                                                verdict as current
      - invalid, no usable prior             -> write the failure, so the UI can
                                                render "Failed (Retry)" instead
                                                of nothing at all

    Extracted so the nightly batch and the dashboard's per-ticker re-analyze
    button cannot disagree. They did: the batch applied all four rules, while
    analyze_single_ticker wrote whatever it got. A transient API failure behind
    that button therefore replaced a good ACCUMULATE with a
    HOLD/"Analysis pending"/model_used="Error" stub -- destroying the verdict
    rather than keeping it. The Sentiment counterpart already guarded against
    this, so the two features behaved differently on the same click.
    """
    if _is_valid_view(view):
        return carry_news_risk(view, old_view)
    if _is_valid_view(old_view):
        age = _view_age_days(old_view)
        if age is not None and age > EXPERT_STALE_DAYS:
            return stale_view_fallback(f"previous view is {age:.1f} days old")
        return None
    return view


def apply_regenerated_view(store, ticker, view):
    """Put a freshly generated `view` into `store` under the persistence rules
    of resolve_persisted_view. Returns True if the store changed.

    The one place a regenerated view enters a store, so the nightly batch, the
    per-ticker button and the dashboard's bulk re-analyze cannot disagree. The
    bulk path used to do `if _is_valid_view(view): store[tk] = view` and
    otherwise keep the prior unconditionally -- so a prior that had aged past
    EXPERT_STALE_DAYS was never replaced by the honest pending placeholder the
    other two paths write."""
    to_store = resolve_persisted_view(view, store.get(ticker))
    if to_store is None:
        return False
    store[ticker] = to_store
    return True


def analyze_single_ticker(ticker, row_data, api_key, active_alerts_text=None, is_retry=True, client=None,
                          fundamental_view=_LOAD_FUNDAMENTALS):
    """Regenerate one ticker's Expert Take and persist it.

    Returns the stored view, or None when generation failed and the existing
    view was kept (same contract as
    fundamentals_eval.analyze_single_ticker_sentiment).

    `client` lets a caller looping over tickers reuse one RotatingGeminiClient --
    see analyze_single_ticker_sentiment for why that matters."""
    client = client or llm_util.make_client(api_key)
    view = generate_expert_view(client, row_data, active_alerts_text=active_alerts_text, is_retry=is_retry,
                                fundamental_view=fundamental_view)
    all_views = load_expert_views()
    if not apply_regenerated_view(all_views, ticker, view):
        return None
    save_expert_views(all_views)
    return all_views[ticker]

# Trigger Streamlit Cloud hot-reload
