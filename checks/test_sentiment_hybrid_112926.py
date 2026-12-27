"""Sentiment from the Stage export's words plus the AI job's hard events (owner, 2026-11-29).

The AI rule let one quoted "cautious" line (-6) or one downgrade (-3) outvote a quarter worth at most +2: on
2026-11-29, 11 of its 20 Negatives were stocks the export rated Strong or Excellent with Optimistic or Bullish
management. The owner's rule ("option C"): Curr Result (Excellent +2, Strong +1, Average / Neutral 0, Weak -1,
Poor -2) plus Curr Mgmt (Bullish +2, Optimistic 0 since 2026-12-27, Neutral 0, Cautious -1, Bearish / Poor -2) plus the AI
signals at small weights, never counting one thing twice -- a named firm's upgrade / downgrade +/-1 always; only when
Curr Mgmt has no word, guidance raised / lowered +/-2 and vs a quoted consensus +/-1 (capped together at +/-2) and
the quoted outlook +/-1; a beat / miss +/-1 only when Curr Result has none; the profit change never; +2 or more Positive, -2
or less Negative, else Neutral. A stock with no export word keeps the AI rule. Prev Result / Prev Mgmt are shown,
never counted.

  H1  the rule, case by case, against expected labels worked out by hand (not by the code under test)
  H2  apply_view_fields_to_rows attaches the label and its detail after the Stage fields
  H3  the publish to Claude chat sends the same label and what decided it, a stock with no AI view included
  H4  filters and alert rules read the new label
  H5  the dashboard's cell: label, colour, tag and hover follow the rule

Offline: invented tickers, no data files, no network (the render uses a throwaway copy of the repo).
"""

import json
import os
import re
import shutil
import sys
import tempfile
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import filters  # noqa: E402
import fundamentals_eval as fe  # noqa: E402
import stock_data as sd  # noqa: E402

fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


NOW = (datetime.now(timezone.utc) - timedelta(hours=3)).strftime("%Y-%m-%d %H:%M")
OLD = (datetime.now(timezone.utc) - timedelta(days=9)).strftime("%Y-%m-%d %H:%M")


def view(**kw):
    """A fresh AI view the guard accepts, with whatever facts the case needs. No signal by default (a steady
    outlook); each case adds its own."""
    base = {"sentiment": "Negative", "as_of": NOW, "earnings_summary": "Q2 revenue +20% YoY, PAT +30% YoY",
            "future_guidance": "N/A", "analyst_coverage": "N/A", "eps_value": "1.23", "profit_yoy_pct": 30.0,
            "outlook_tone": "steady", "outlook_quote": "Management: demand is steady.",
            "sentiment_drivers": ["Outlook cautious", "PAT +30% YoY"]}
    base.update(kw)
    return base


CAUTIOUS = {"outlook_tone": "cautious", "outlook_quote": "Management: near-term margin pressure."}


def row(cr=None, cm=None, pr=None, pm=None):
    return {"ticker": "ACME.NS", "curr_result": cr, "curr_mgmt": cm, "prev_result": pr, "prev_mgmt": pm}


# --- H1 the rule --------------------------------------------------------------------------------------------
# (result, mgmt, view facts, expected label, expected points) -- the points worked out by hand from the table.
CASES = [
    ("Excellent", "Bullish", {}, "Positive", 4),
    # Optimistic adds nothing (owner, 2026-12-27): it is the export's most common word and did not go with better
    # returns, so Strong + Optimistic alone is Neutral and an Excellent quarter is still Positive.
    ("Strong", "Optimistic", {}, "Neutral", 1),
    ("Excellent", "Optimistic", {}, "Positive", 2),
    ("Average", "Optimistic", {}, "Neutral", 0),
    ("Poor", "Optimistic", {}, "Negative", -2),
    ("Strong", "Bullish", {}, "Positive", 3),
    ("Strong", "Neutral", {}, "Neutral", 1),
    ("Average", "Neutral", {}, "Neutral", 0),
    ("Weak", "Cautious", {}, "Negative", -2),
    ("Poor", "Neutral", {}, "Negative", -2),
    ("Weak", "Neutral", {}, "Neutral", -1),
    ("Poor", "Bearish", {}, "Negative", -4),
    ("Neutral", "Poor", {}, "Negative", -2),
    # Guidance is part of what Curr Mgmt rates: it counts only when Curr Mgmt has no word ("Neutral" is a word).
    ("Strong", "Optimistic", {"guidance_change": "lowered"}, "Neutral", 1),
    ("Average", "Neutral", {"guidance_change": "raised"}, "Neutral", 0),
    ("Strong", None, {"guidance_change": "lowered"}, "Neutral", -1),
    ("Average", None, {"guidance_change": "raised"}, "Positive", 2),
    ("Excellent", "Neutral", {"analyst_firm": "Acme Securities", "analyst_action": "downgrade", "analyst_check": "confirmed"}, "Neutral", 1),
    ("Strong", "Neutral", {"analyst_firm": "Acme Securities", "analyst_action": "upgrade", "analyst_check": "confirmed"}, "Positive", 2),
    # An algorithmic rating site is not an analyst (NON_ANALYST_SOURCES), nor is an unnamed one.
    ("Strong", "Neutral", {"analyst_firm": "Zacks Research", "analyst_action": "upgrade", "analyst_check": "confirmed"}, "Neutral", 1),
    ("Strong", "Neutral", {"analyst_firm": "N/A", "analyst_action": "upgrade", "analyst_check": "confirmed"}, "Neutral", 1),
    # The outlook is management's tone, which Curr Mgmt already is: it counts only when Curr Mgmt has no word
    # ("Neutral" is a word), and then only with management's quote (as in score_sentiment).
    ("Strong", "Optimistic", CAUTIOUS, "Neutral", 1),
    ("Strong", "Neutral", {"outlook_tone": "improving", "outlook_quote": "Management: demand is strong."}, "Neutral", 1),
    ("Strong", None, {"outlook_tone": "improving", "outlook_quote": "Management: demand is strong."}, "Positive", 2),
    ("Strong", None, {"outlook_tone": "improving", "outlook_quote": ""}, "Neutral", 1),
    ("Weak", "Ecstatic", CAUTIOUS, "Negative", -2),
    # A beat or miss judges the quarter, which Curr Result already rates: only when Curr Result has no word.
    ("Strong", "Neutral", {"results_vs_estimate": "beat"}, "Neutral", 1),
    ("Pending", "Optimistic", {"results_vs_estimate": "beat"}, "Neutral", 1),
    (None, "Cautious", {"results_vs_estimate": "miss"}, "Negative", -2),
    ("Average", "Optimistic", {"results_vs_estimate": "miss"}, "Neutral", 0),
    # Guidance vs consensus counts +/-1, only with the quoted comparison.
    ("Strong", None, {"guidance_vs_consensus": "below", "guidance_consensus_quote": "guided below the $5 est."}, "Neutral", 0),
    ("Strong", None, {"guidance_vs_consensus": "below"}, "Neutral", 1),
    ("Strong", "Optimistic", {"guidance_vs_consensus": "below", "guidance_consensus_quote": "q"}, "Neutral", 1),
    # One guidance event counts once: raised / lowered and vs consensus together are capped at +/-2.
    ("Average", None, {"guidance_change": "raised", "guidance_vs_consensus": "above",
                       "guidance_consensus_quote": "q"}, "Positive", 2),
    ("Excellent", None, {"guidance_change": "lowered", "guidance_vs_consensus": "below",
                         "guidance_consensus_quote": "q"}, "Neutral", 0),
    ("Average", None, {"guidance_change": "raised", "guidance_vs_consensus": "below",
                       "guidance_consensus_quote": "q"}, "Neutral", 1),
    ("Excellent", "Optimistic", {"guidance_change": "lowered", "guidance_vs_consensus": "below",
                                 "guidance_consensus_quote": "q"}, "Positive", 2),
    # The profit change itself is never counted.
    ("Average", "Neutral", {"profit_yoy_pct": 380.0}, "Neutral", 0),
    # Everything at once: 2 + 0, downgrade -1; the guidance, the outlook and the miss are covered by the export
    # words = +1.
    ("Excellent", "Optimistic", {**CAUTIOUS, "guidance_change": "lowered", "guidance_vs_consensus": "below",
                                 "guidance_consensus_quote": "q", "analyst_firm": "Acme Securities",
                                 "analyst_action": "downgrade", "analyst_check": "confirmed", "results_vs_estimate": "miss"}, "Neutral", 1),
    # Pending, an unknown word or a blank adds nothing; the other side still decides.
    ("Pending", "Bullish", {}, "Positive", 2),
    ("Euphoric", "Optimistic", {}, "Neutral", 0),
    (None, "Cautious", {"guidance_change": "lowered"}, "Neutral", -1),
    ("Weak", None, {"guidance_change": "lowered", **CAUTIOUS}, "Negative", -4),
]
for cr, cm, facts, want, pts in CASES:
    d = fe.sentiment_for_row(row(cr, cm), view(**facts))
    check(d["basis"] == "export" and d["label"] == want and d["points"] == pts,
          f"H1: {cr} + {cm} + {facts or 'no events'} -> {want} ({pts:+d}); got {d['label']} ({d['points']})")

d = fe.sentiment_for_row(row("Strong", "Bullish"), view(**CAUTIOUS, results_vs_estimate="beat"))
check(d["label"] == "Positive" and d["points"] == 3,
      "H1: one cautious quote no longer outvotes the quarter (the AI rule alone said Negative: -6 + 1 + 1)")
check(d["drivers"] == ["Results Strong (+1)", "Management Bullish (+2)"],
      f"H1: the quote and the beat are covered by the export words, so only those two count ({d['drivers']})")
d = fe.sentiment_for_row(row("Strong", None), view(guidance_change="lowered", guidance_vs_consensus="below",
                                                    guidance_consensus_quote="q"))
check(d["drivers"][-1] == "Guidance lowered + below consensus (-2, capped)" and d["points"] == -1,
      f"H1: the capped guidance is one driver and says so ({d['drivers']})")
d = fe.sentiment_for_row(row(None, "Optimistic"), view(results_vs_estimate="beat", guidance_change="raised"))
check(d["drivers"] == ["Management Optimistic (+0)", "Beat consensus estimates (+1)"],
      f"H1: with Curr Result missing the beat fills that side; Curr Mgmt covers the guidance ({d['drivers']})")
d = fe.sentiment_for_row(row("Strong", None), view(guidance_change="raised", analyst_firm="Acme Securities",
                                                    analyst_action="downgrade", analyst_check="confirmed", **CAUTIOUS))
check(d["drivers"] == ["Results Strong (+1)", "Guidance raised (+2)", "Outlook cautious (-1)",
                       "Downgrade by Acme Securities (-1)"] and d["label"] == "Neutral",
      f"H1: with Curr Mgmt missing, the guidance and the outlook fill that side; the downgrade always counts ({d['drivers']})")
d = fe.sentiment_for_row(row("Strong", "Bullish"), view(as_of=OLD, guidance_change="lowered", **CAUTIOUS))
check(d["label"] == "Positive" and d["points"] == 3 and d["flag"] == "STALE",
      "H1: a stale AI view adds no events (its guidance is not this quarter's); the export words still decide")
d = fe.sentiment_for_row(row("Strong", "Bullish"), {})
check(d["label"] == "Positive" and d["flag"] == "NO_DATA", "H1: with no AI view at all the export words decide")
d = fe.sentiment_for_row(row("Excellent", "Optimistic", "Strong", "Bullish"), view())
check(d["trend"] == ["Results improving (Strong → Excellent)", "Management weakening (Bullish → Optimistic)"]
      and d["points"] == 2, f"H1: the previous quarter is shown as a trend and not counted ({d['trend']})")
# Optimistic and Neutral score the same since 2026-12-27, but one is still a better tone than the other: the trend ranks
# the words, not their points, or this change would have stopped showing.
for was, now, want in (("Optimistic", "Neutral", ["Management weakening (Optimistic → Neutral)"]),
                       ("Neutral", "Optimistic", ["Management improving (Neutral → Optimistic)"]),
                       ("Optimistic", "Bullish", ["Management improving (Optimistic → Bullish)"]),
                       ("Cautious", "Optimistic", ["Management improving (Cautious → Optimistic)"]),
                       ("Optimistic", "Optimistic", []), ("Bearish", "Poor", [])):
    d = fe.sentiment_for_row(row("Strong", now, "Strong", was), view())
    check(d["trend"] == want, f"H1: management {was} -> {now} reads {want or 'no change'} ({d['trend']})")
check(fe.sentiment_for_row(row("Strong", "Neutral", "Strong", "Neutral"), view())["trend"] == [],
      "H1: no trend when nothing moved")

# The AI fallback, unchanged: neither side has a known word.
for r_ in (row(), row("Pending", None), row("Euphoric", "Ecstatic")):
    v = view(sentiment="Negative")
    d = fe.sentiment_for_row(r_, v)
    check(d["basis"] == "ai" and d["label"] == fe._validate_sentiment(v)[0] == "Negative"
          and d["drivers"] == v["sentiment_drivers"] and d["points"] is None,
          f"H1: no export word ({r_['curr_result']}, {r_['curr_mgmt']}) keeps the AI rule and its drivers")
d = fe.sentiment_for_row(row(), view(as_of=OLD))
check(d["basis"] == "ai" and d["label"] == "Unknown" and d["flag"] == "STALE" and d["drivers"] == [],
      "H1: on the AI basis the guard still applies (a stale view is Unknown, its drivers withheld)")
check(fe.sentiment_for_row({}, {})["label"] == "Unknown", "H1: nothing at all is Unknown")

# --- H1b material news events (owner, 2026-11-29): +/-1 each while under 14 days old, always on the export basis --
import expert_views as ev  # noqa: E402
from datetime import date as _date  # noqa: E402

TODAY = _date(2026, 11, 29)
UP = {"material_positive": True, "category": "very large order or contract win", "date": "2026-11-25", "check": "confirmed",
      "quote": "Acme wins an order worth a year's revenue (Exchange filing, 2026-11-25)"}
RISK = {"material_negative": True, "category": "accident, fire or safety incident", "date": "2026-11-28", "check": "confirmed",
        "quote": "Fire halts Acme's main plant (Exchange filing, 2026-11-28)"}
d = fe.sentiment_for_row(row("Strong", "Optimistic"), view(), {"news_upside": UP}, TODAY)
check(d["label"] == "Positive" and d["points"] == 2
      and d["drivers"][-1] == "News: very large order or contract win, 2026-11-25 (+1)"
      and d["news"][0]["quote"].startswith("Acme wins"),
      f"H1b: a big order lifts Strong + Optimistic (+1) to Positive, quoted ({d['drivers']})")
d = fe.sentiment_for_row(row("Excellent", "Optimistic"), view(), {"news_risk": RISK}, TODAY)
check(d["label"] == "Neutral" and d["points"] == 1, "H1b: a plant fire takes Excellent + Optimistic (+2) to Neutral (+1)")
# The write-up never sees its own news (2026-11-29 review): the job's prompt takes Sentiment without the events this
# job recorded on an earlier night, and the verdict's context line a Conviction worked out from that label.
import expert_views as _ev  # noqa: E402
_d = fe.sentiment_for_row(row("Strong", "Optimistic"), view(), {"news_upside": UP}, TODAY)
_r = dict(row("Strong", "Optimistic"), sentiment=_d["label"], sentiment_detail=_d, conviction="High",
          strength_scans=4, scan_count=5, stage="S2 Advancing", ta_rules="Maintain/Add")
_s = _ev._row_sentiment(_r, view())
_w = _ev._row_for_write_up(_r, _s)
_ctx = _ev.decide_expert_verdict(_w, _s)[1][-1]
check(_d["label"] == "Positive" and _s == "Neutral" and _w["conviction"] == "Medium" and _r["conviction"] == "High"
      and "Sentiment Neutral · Conviction Medium" in _ctx,
      f"N6: the write-up's prompt reads Sentiment without the job's own news (+2 Positive -> +1 Neutral), and Conviction "
      f"from that (4 strength scans: High -> Medium); the row itself is untouched ({_s}, {_w['conviction']}, {_ctx})")
_rd = fe.sentiment_for_row(row("Strong", "Bullish"), view(), {"news_upside": UP}, TODAY)
check(_ev._row_sentiment(dict(row("Strong", "Bullish"), sentiment=_rd["label"], sentiment_detail=_rd), view()) == "Positive",
      "N6: ...a label that holds without the news is unchanged (+4 -> +3, Positive)")
check(_ev._row_sentiment({"sentiment": "Negative", "sentiment_detail": {"basis": "ai", "drivers": []}}, view()) == "Negative"
      and _ev._row_sentiment({}, {}) == "Unknown" and _ev._row_for_write_up({"stage": "S1"}, "Positive") == {"stage": "S1"},
      "N6: the AI basis counts no news and is kept; nothing attached reads Unknown; a row with no Conviction is left alone")
# The reasoning note (2026-11-29): only when the export decided and the AI write-up's own (guarded) call differs.
_n = fe.sentiment_for_row(row("Excellent", "Optimistic"), view(sentiment="Negative"))
check(_n["label"] == "Positive" and _n["ai_label"] == "Negative" and "its own call was Negative" in fe.reasoning_note(_n),
      f"N7: Positive from the export with a write-up that argued Negative gets the note ({fe.reasoning_note(_n)})")
check(fe.reasoning_note(fe.sentiment_for_row(row("Excellent", "Optimistic"), view(sentiment="Positive"))) is None,
      "N7: ...none when the two agree")
check(fe.reasoning_note(fe.sentiment_for_row(row(), view(sentiment="Negative"))) is None,
      "N7: ...none on the AI basis (the reasoning is the rule there)")
check(fe.reasoning_note(fe.sentiment_for_row(row("Strong", "Bullish"), view(sentiment="Negative", as_of="2026-01-01 00:00"))) is None
      and fe.reasoning_note(None) is None,
      "N7: ...none for a view the guard set aside (its own note says so), or no detail at all")
d = fe.sentiment_for_row(row("Average", "Optimistic"), view(), {"news_upside": UP, "news_risk": RISK}, TODAY)
check(d["points"] == 0 and len(d["news"]) == 2, "H1b: one event each way cancels")
d = fe.sentiment_for_row(row("Average", "Optimistic"), view(), {"news_upside": {**UP, "date": "2026-11-10"}}, TODAY)
check(d["points"] == 0 and d["news"] == [], "H1b: an event older than 14 days no longer counts")
for bad in ({**UP, "quote": ""}, {**UP, "category": "routine order"}, {**UP, "material_positive": False},
            {**UP, "date": "2026-12-05"}):
    d = fe.sentiment_for_row(row("Average", "Optimistic"), view(), {"news_upside": bad}, TODAY)
    check(d["points"] == 0, f"H1b: an unquoted, unlisted, unflagged or future-dated event does not count ({bad})")
for cat in ev.NEWS_RISK_CATEGORIES:
    d = fe.sentiment_for_row(row("Excellent", "Optimistic"), view(), {"news_risk": {**RISK, "category": cat}}, TODAY)
    want = 1 if cat in ("plant or operations disruption", "accident, fire or safety incident",
                        "fraud or accounting irregularities", "debt default or credit-rating downgrade",
                        "lost major contract or customer") else 2
    check(d["points"] == want, f"H1b: a '{cat}' risk {'counts -1' if want == 1 else 'stays the Expert Take flag only'}")
check(fe.sentiment_for_row(row(), view(sentiment="Negative"), {"news_upside": UP}, TODAY)["label"] == "Negative",
      "H1b: on the AI basis (no export words) the AI rule is unchanged")

n = ev.normalize_view({"news_upside": {"material_positive": True, "category": "Very large order", "date": "2026-11-25T10:00",
                                      "quote": " q "}})["news_upside"]
check(n == {"material_positive": True, "category": "very large order or contract win", "date": "2026-11-25", "quote": "q"},
      f"H1b: the model's news_upside is tidied like news_risk (a shortened category matched) ({n})")
check(ev.news_upside_active(UP, TODAY) and not ev.news_upside_active({**UP, "material_positive": False}, TODAY),
      "H1b: news_upside_active mirrors news_risk_active")
carried = ev.carry_news_risk({"news_upside": None, "news_risk": None}, {"news_upside": UP, "news_risk": RISK, "as_of": "x"}, TODAY)
check(carried["news_upside"]["carried_from"] == "x" and carried["news_risk"]["carried_from"] == "x",
      "H1b: a still-active event is carried over a night the search missed it, both kinds")
check("accident, fire or safety incident" in ev.NEWS_RISK_CATEGORIES and len(ev.NEWS_UPSIDE_CATEGORIES) == 5,
      "H1b: the risk list names accidents; five upside categories")
_src = (REPO / "expert_views.py").read_text()
check('"news_upside": {{' in _src and "NEWS UPSIDE." in _src and "For an order or contract, give its value." in _src,
      "H1b: the write-up prompt asks for news_upside, and the search for order values")

# --- H2 attached to rows ------------------------------------------------------------------------------------
stage = {"meta": {}, "tickers": {
    "ACME.NS": {"stage": "S2 Advancing", "curr_result": "Excellent", "curr_mgmt": "Optimistic",
                "prev_result": "Strong", "prev_mgmt": "Optimistic", "uploaded": "2026-11-29"},
    "ZED.NS": {"stage": "S4 Decline", "curr_result": "Weak", "curr_mgmt": "Bearish", "uploaded": "2026-11-29"}}}
rows = [{"ticker": t, "last_close": 10.0} for t in ("ACME.NS", "ZED.NS", "QUX")]
fund = {"ACME.NS": view(sentiment="Negative"), "ZED.NS": view(sentiment="Positive", outlook_tone="improving"),
        "QUX": view(sentiment="Positive", outlook_tone="improving", outlook_quote="Management: demand is strong.")}
_today_iso = datetime.now(timezone.utc).date().isoformat()
sd.apply_view_fields_to_rows(rows, fund, {"ZED.NS": {"news_upside": {**UP, "date": _today_iso}}}, set(), stage)
by = {r["ticker"]: r for r in rows}
check(by["ACME.NS"]["sentiment"] == "Positive" and by["ACME.NS"]["sentiment_detail"]["basis"] == "export",
      "H2: a row the export rates gets the export-based label (the AI view alone said Negative)")
check(by["ZED.NS"]["sentiment"] == "Negative" and by["ZED.NS"]["sentiment_detail"]["points"] == -2,
      "H2: Weak + Bearish is Negative whatever the AI view said; the stored write-up's big order counts (-3 + 1)")
check(by["QUX"]["sentiment"] == "Positive" and by["QUX"]["sentiment_detail"]["basis"] == "ai",
      "H2: a row the export has no word for keeps the AI rule")
check(by["ACME.NS"]["sentiment_detail"]["trend"] == ["Results improving (Strong → Excellent)"],
      "H2: the trend rides on the row for the cell")

# --- H3 published -------------------------------------------------------------------------------------------
import publish_market  # noqa: E402

snap = {"generated_at": "2026-11-29T05:00:00+00:00", "per_market": {"wl1": [
    {"ticker": "ACME.NS", "company_name": "Acme", "last_close": 10.0, "sentiment": "Negative"},
    {"ticker": "ZED.NS", "company_name": "Zed", "last_close": 5.0},
    {"ticker": "QUX", "company_name": "Qux", "last_close": 7.0, "sentiment": "Positive",
     "sentiment_detail": fe.sentiment_for_row({}, fund["QUX"])}]}}
fund_pub = {"ACME.NS": fund["ACME.NS"], "QUX": fund["QUX"]}          # ZED has no AI view
recs = {r["ticker"]: r for r in publish_market.screener_records(snap, {}, fund_pub, dict(sd.DEFAULT_SETTINGS), stage=stage)}
a_s = recs["ACME.NS"]["ai"]["sentiment"]
check(a_s["sentiment"] == "Positive" and a_s["sentiment_basis"] == "export"
      and a_s["sentiment_drivers"] == ["Results Excellent (+2)", "Management Optimistic (+0)"]
      and a_s["sentiment_trend"] == ["Results improving (Strong → Excellent)"],
      f"H3: the publish recomputes the label with the upload and sends what decided it ({a_s.get('sentiment_drivers')})")
check(recs["ZED.NS"]["ai"].get("sentiment", {}).get("sentiment") == "Negative",
      "H3: a stock with export words but no AI view is still published with its label")
q_s = recs["QUX"]["ai"]["sentiment"]
check(q_s["sentiment"] == "Positive" and q_s["sentiment_basis"] == "ai" and q_s["sentiment_drivers"] == fund["QUX"]["sentiment_drivers"],
      "H3: on the AI basis the AI view's own drivers are published")
check(snap["per_market"]["wl1"][0]["sentiment"] == "Negative", "H3: the snapshot rows are left untouched")
check(a_s.get("ai_rule_sentiment") == "Negative" and "its own call was Negative" in str(a_s.get("reasoning_note"))
      and a_s.get("reasoning") == fund["ACME.NS"].get("reasoning"),
      f"H3: when the AI write-up argued for another label, Claude chat gets that label and a note beside the reasoning "
      f"({a_s.get('ai_rule_sentiment')}, {a_s.get('reasoning_note')})")
check("reasoning_note" not in q_s and "ai_rule_sentiment" not in q_s,
      "H3: ...and on the AI basis, where the reasoning is the rule, no note")

# --- H4 filters ---------------------------------------------------------------------------------------------
cond = {"metric_a": "sentiment", "operator": "in", "compare_type": "value", "value": ["Positive"]}
check(filters.passes_filter(by["ACME.NS"], cond) and not filters.passes_filter(by["ZED.NS"], cond),
      "H4: a Sentiment filter or alert rule reads the new label")
check(set(filters.CATEGORICAL_METRICS["sentiment"]) >= {"Positive", "Neutral", "Negative", "Unknown"},
      "H4: the label stays inside the filter's vocabulary")

# --- H5 the dashboard's cell --------------------------------------------------------------------------------
APP = tempfile.mkdtemp(prefix="sent_hybrid_")
shutil.rmtree(APP)
shutil.copytree(REPO, APP, ignore=shutil.ignore_patterns(
    ".git", "*.json", ".env", "__pycache__", "data", "checks", "docs", ".claude", ".agents", ".github", ".devcontainer"))
os.chdir(APP)
for _name in [n for n, m in sys.modules.items() if str(getattr(m, "__file__", "") or "").startswith(str(REPO))]:
    del sys.modules[_name]
sys.path[:] = [p for p in sys.path if p != str(REPO)]
sys.path.insert(0, APP)
for k in ("DATA_REPO_TOKEN", "GITHUB_TOKEN", "DISCORD_WEBHOOK_URL", "GEMINI_API_KEY", "AUTH_USERNAME", "AUTH_PASSWORD"):
    os.environ[k] = ""
os.environ["SKIP_GITHUB_PULL"] = "1"

TICKERS = ["ACME.NS", "ZED.NS", "QUX"]
json.dump({"wl1": {"label": "List 1", "benchmark": "^CRSLDX"}}, open("markets.json", "w"))
json.dump({"wl1": TICKERS}, open("watchlist.json", "w"))
json.dump({"all_invested": ["wl1"], "all_watchlist": ["wl1"]}, open("watchlist_groups.json", "w"))
json.dump({t: {"index": "Nifty 500", "benchmark": "^CRSLDX"} for t in TICKERS}, open("ticker_index.json", "w"))
json.dump(stage, open("stage_analysis.json", "w"))
json.dump(fund, open("fundamentals.json", "w"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import yfinance as yf  # noqa: E402

DATES = pd.bdate_range(end="2026-11-27", periods=400)


def _series(symbol):
    rng = np.random.default_rng(zlib.crc32(symbol.encode()))
    close = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.02, len(DATES))))
    return pd.DataFrame({"Open": close * 0.995, "High": close * 1.01, "Low": close * 0.99, "Close": close,
                         "Volume": rng.integers(100_000, 5_000_000, len(DATES))}, index=DATES)


class _Ticker:
    def __init__(self, symbol):
        self.symbol = symbol

    @property
    def info(self):
        return {"longName": f"Company {self.symbol}", "quoteType": "EQUITY"}

    def history(self, **kw):
        return _series(self.symbol)

    def __getattr__(self, name):
        return pd.DataFrame()


yf.download = lambda symbols, **kw: pd.concat(
    {s: _series(s) for s in (symbols if isinstance(symbols, (list, tuple)) else symbols.split())}, axis=1)
yf.Ticker = _Ticker

import stock_data as sd2  # noqa: E402

_settings = sd2.load_settings()
_, _as_of, _per_market = sd2.fetch_all_markets(settings=_settings)
sd2.save_data_snapshot(_as_of, _per_market, settings=_settings)

import breadth_charts  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

breadth_charts.is_mobile = lambda ua: False
at = AppTest.from_file(os.path.join(APP, "app.py"), default_timeout=600)
at.session_state["authenticated"] = True
at.run()
errs = [str(e.value)[:300] for e in at.exception]
check(not errs, f"H5: the app renders ({errs})")
html = next((b.value for b in at.markdown if "<table" in b.value), "")


HEADS = [re.sub(r"<[^>]+>", "", h).strip() for h in re.findall(r"<th[^>]*>(.*?)</th>", html, re.S)]
SCOL = next((i for i, h in enumerate(HEADS) if h == "Sentiment" or h.startswith("Sentiment ")), None)
check(SCOL is not None, f"H5: the Sentiment column is shown ({HEADS[:12]})")


def cell(ticker):
    tr = next((r for r in re.findall(r"<tr>(.*?)</tr>", html, re.S) if re.search(rf">{re.escape(ticker)}<", r)), "")
    cells = re.findall(r"<td[^>]*>.*?</td>", tr, re.S)
    return cells[SCOL] if SCOL is not None and SCOL < len(cells) else ""


acme, zed, qux = cell("ACME.NS"), cell("ZED.NS"), cell("QUX")
hover = acme.replace("&#10;", "\n")
check("🐂 Bullish" in acme and "#00C853" in acme, "H5: the export-rated stock shows Bullish in green (its AI view said Negative)")
check("Decided by: Results Excellent (+2); Management Optimistic (+0) = +2" in hover,
      "H5: the hover says what decided it, with the total")
check("Outlook: steady" in hover, "H5: the AI's outlook quote is still shown")
check("Vs last quarter (shown, not counted): Results improving" in hover, "H5: the hover shows the trend")
check("🐻 Bearish" in zed, "H5: Weak + Bearish shows Bearish")
check("Reasoning (AI write-up -- its own call was Negative, under the AI-only rule; not used for this label" in hover,
      "H5: the reasoning that argued for Negative is marked as the AI rule's own call, not this label's")
q_hover = qux.replace("&#10;", "\n")
check("🐂 Bullish" in qux and "Decided by: Outlook cautious; PAT +30% YoY" in q_hover and " = +" not in q_hover,
      "H5: the stock with no export words keeps the AI rule's label and its own drivers, with no export total")
check("\nReasoning: " in q_hover and "its own call" not in q_hover, "H5: ...with its reasoning unmarked")

os.chdir(REPO)
shutil.rmtree(APP, ignore_errors=True)
print("FAILURES:", fails)
sys.exit(fails)
