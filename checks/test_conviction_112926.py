"""Conviction beside Expert Take, and the ownership / growth scans in Sentiment (owner, 2026-11-29).

Conviction is High / Medium / Low and never changes Expert Take's verdict: Sentiment Positive +1 / Negative -1;
for a stock the Stage export scanned, the owner's strength scans (3-5 +1, 6+ +2); for a stock with no scans, or
before any strength scan is chosen, weekly RS and the 52-week high (RS > 0 within 10% +1, RS > 10 within 5% +2);
+2 High, -1 Low. Sentiment gains +1 for any ownership-buying scan and -1 for any ownership-selling scan. The scan groups are the
owner's, in settings.json (`scan_groups`), set in Settings: no scan name is in the code (the repo is public).

  C1  the Conviction rule, case by case, against grades worked out by hand
  C2  the scan groups: tidied, case-insensitive, one group per scan; empty by default
  C3  Sentiment's ownership buying / selling and growth scans
  C7  2026-12-26: the ownership groups read the Wrap lists as well (one point at most, Strength never does), a weak
      price takes a point off Conviction, and the hover names the export's warnings without counting them
  C8  2026-12-27: credit-rating scans, +1 / -1 in Sentiment from any of the three lists, once with the news, and an
      upgrade scan refused while the news holds a downgrade from the last 90 days
  C4  wired in: rows, filters and alert rules, the publish to Claude chat
  C5  the rendered table: the column after Expert Take, coloured, with the parts on hover; a layout saved before
      it gets it once; the Settings dialog's Scan groups panel
  C6  the hovers say why: Conviction's names Sentiment's own parts; Expert Take's context line names Conviction,
      which never changes the verdict

Offline: invented tickers and scan names, no data files, no network.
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

import conviction as cv  # noqa: E402
import filters  # noqa: E402
import fundamentals_eval as fe  # noqa: E402
import stock_data as sd  # noqa: E402

fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


GROUPS = {"strength": ["Scan A", "Scan B", "Scan C", "Scan D", "Scan E", "Scan F"],
          "flow_buy": ["Flow X"], "bearish": ["Bear Y"]}


def row(sentiment=None, scans=None, rs=None, dist=None, count=None):
    r = {"ticker": "ACME.NS", "sentiment": sentiment, "scans": scans, "rs_weekly": rs, "week52_distance": dist}
    r["scan_count"] = count if count is not None else (len(scans) if scans is not None else None)
    return r


# --- C1 the rule --------------------------------------------------------------------------------------------
# (sentiment, scans, rs, dist, groups, expected grade, expected points)
CASES = [
    ("Positive", ["Scan A", "Scan B", "Scan C", "Scan D", "Scan E", "Scan F"], None, None, GROUPS, "High", 3),
    ("Positive", ["Scan A", "Scan B", "Scan C"], None, None, GROUPS, "High", 2),
    ("Neutral", ["Scan A", "Scan B", "Scan C"], None, None, GROUPS, "Medium", 1),
    ("Neutral", ["Scan A", "Scan B"], None, None, GROUPS, "Medium", 0),
    ("Negative", ["Scan A"], None, None, GROUPS, "Low", -1),
    ("Negative", ["Scan A", "Scan B", "Scan C", "Scan D", "Scan E", "Scan F"], None, None, GROUPS, "Medium", 1),
    # Growth or flow scans are not strength scans; a strength scan counts once whatever its case.
    ("Neutral", ["Flow X", "Growth Z", "scan a", "SCAN B"], None, None, GROUPS, "Medium", 0),
    ("Neutral", [], None, None, GROUPS, "Medium", 0),
    # A scanned stock uses its scans, never the price proxy, once a strength group is set.
    ("Neutral", [], 20.0, 1.0, GROUPS, "Medium", 0),
    # No scans (the US): the price proxy.
    ("Positive", None, 12.0, 4.0, GROUPS, "High", 3),
    ("Neutral", None, 12.0, 4.0, GROUPS, "High", 2),
    ("Neutral", None, 12.0, 6.0, GROUPS, "Medium", 1),
    ("Neutral", None, 5.0, 9.9, GROUPS, "Medium", 1),
    ("Neutral", None, 5.0, 10.1, GROUPS, "Medium", 0),
    ("Neutral", None, 0.0, 2.0, GROUPS, "Medium", 0),
    ("Negative", None, -3.0, 25.0, GROUPS, "Low", -1),
    ("Positive", None, None, 3.0, GROUPS, "Medium", 1),
    # No strength group chosen yet: a scanned stock uses the price proxy too.
    ("Neutral", ["Scan A", "Scan B", "Scan C"], 12.0, 3.0, {}, "High", 2),
    ("Positive", ["Scan A", "Scan B", "Scan C"], None, None, None, "Medium", 1),
]
for sent, scans, rs, dist, groups, want, pts in CASES:
    d = cv.conviction_for_row(row(sent, scans, rs, dist), groups)
    check(d["label"] == want and d["points"] == pts,
          f"C1: {sent}, scans {scans}, RS {rs}, {dist}% under the high, groups {'set' if groups else 'empty'} -> "
          f"{want} ({pts:+d}); got {d['label']} ({d['points']:+d})")
d = cv.conviction_for_row(row("Positive", ["Scan A", "Scan B", "Scan C", "Bear Y"]), GROUPS)
check(d["points"] == 2 and not any("Bear" in x for x in d["reasons"]),
      "C1: a bearish scan is counted in Sentiment, not again here")
d = cv.conviction_for_row(row("Positive", ["Scan A", "Scan B", "Scan C"]), GROUPS)
check(d["reasons"] == ["Sentiment Positive (+1)", "3 strength scan(s) (+1): Scan A, Scan B, Scan C"] and d["basis"] == "scans",
      f"C1: the reasons name each part ({d['reasons']})")
d = cv.conviction_for_row(row("Neutral", None, 12.0, 4.0), GROUPS)
check(d["basis"] == "price" and d["reasons"][-1] == "Weekly RS +12.0, 4.0% under the 52-week high (+2)",
      f"C1: the price proxy says what it read ({d['reasons']})")
check(cv.conviction_for_row({}, None)["label"] == "Medium", "C1: nothing known is Medium")
check(cv.CONVICTION_VALUES == ["High", "Medium", "Low"], "C1: the grades, best first")

# --- C2 the groups ------------------------------------------------------------------------------------------
n = cv.normalize_groups({"strength": [" Scan A ", "scan a", "", "Scan B"], "flow_buy": ["SCAN B", "Flow X"],
                         "bearish": "junk", "other": ["Q"]})
check(n == {"strength": ["Scan A", "Scan B"], "flow_buy": ["Flow X"], "bearish": [], "growth": [], "rating_up": [], "rating_down": []},
      f"C2: groups are trimmed, de-duplicated case-insensitively, one group per scan, junk ignored ({n})")
check(cv.normalize_groups(None) == {k: [] for k in ("strength", "flow_buy", "bearish", "growth", "rating_up", "rating_down")},
      "C2: nothing set is six empty groups")
check(sd.DEFAULT_SETTINGS["scan_groups"] == {"strength": [], "flow_buy": [], "bearish": [], "growth": []},
      "C2: the default groups are empty (no scan name in the public code)")
check("scan_groups" not in sd.calc_settings(dict(sd.DEFAULT_SETTINGS)),
      "C2: the groups are not a calculation setting (editing them never marks the snapshot out of date)")
src = (REPO / "conviction.py").read_text()
check(not re.search(r'\[\s*"[A-Z][^"]+"', src.split('SCAN_GROUP_KEYS =')[1].split("def ")[0].replace(
    'CONVICTION_VALUES = ["High", "Medium", "Low"]', "")),
      "C2: conviction.py lists no scan names")

# --- C3 Sentiment -------------------------------------------------------------------------------------------
NOW = (datetime.now(timezone.utc) - timedelta(hours=3)).strftime("%Y-%m-%d %H:%M")
VIEW = {"sentiment": "Neutral", "as_of": NOW, "earnings_summary": "x", "eps_value": "1"}


def srow(scans, cr="Strong", cm="Neutral"):
    return {"curr_result": cr, "curr_mgmt": cm, "scans": scans, "scan_count": len(scans) if scans is not None else None}


d = fe.sentiment_for_row(srow(["Flow X", "Scan A"]), VIEW, scan_groups=GROUPS)
check(d["label"] == "Positive" and d["points"] == 2 and d["drivers"][-1] == "Ownership buying scan: Flow X (+1)",
      f"C3: an ownership-buying scan adds +1 (Strong + Neutral +1 -> +2) ({d['drivers']})")
d = fe.sentiment_for_row(srow(["Bear Y"], "Excellent", "Optimistic"), VIEW, scan_groups=GROUPS)
check(d["label"] == "Neutral" and d["points"] == 1 and d["drivers"][-1] == "Ownership selling scan: Bear Y (-1)",
      "C3: a bearish scan takes 1 off (Excellent + Optimistic +2 -> +1)")
d = fe.sentiment_for_row(srow(["Flow X", "flow x", "Bear Y"]), VIEW, scan_groups={**GROUPS, "flow_buy": ["Flow X", "Flow W"]})
check(d["points"] == 1, "C3: one each way at most, case-insensitive")
d = fe.sentiment_for_row(srow(["Scan A", "Scan B", "Scan C"]), VIEW, scan_groups=GROUPS)
check(d["points"] == 1, "C3: strength scans do not count in Sentiment (they feed Conviction)")
d = fe.sentiment_for_row(srow(["Flow X"]), VIEW)
check(d["points"] == 1, "C3: with no groups set, scans add nothing")
d = fe.sentiment_for_row({"scans": ["Flow X"], "scan_count": 1}, {**VIEW, "sentiment": "Negative", "eps_value": "1"},
                         scan_groups=GROUPS)
check(d["basis"] == "ai" and d["label"] == fe._validate_sentiment({**VIEW, "sentiment": "Negative"})[0],
      "C3: no export words keeps the AI rule unchanged")

# Growth scans fill a missing Curr Result only (owner, 2026-11-29).
GG = {**GROUPS, "growth": ["Growth Z"]}
d = fe.sentiment_for_row(srow(["Growth Z"], "Pending", "Optimistic"), VIEW, scan_groups=GG)
check(d["points"] == 1 and d["drivers"][-1] == "Growth scan (no Curr Result): Growth Z (+1)",
      f"C3: a growth scan fills a Pending Curr Result (+1) ({d['drivers']})")
d = fe.sentiment_for_row(srow(["Growth Z"], None, "Optimistic"), VIEW, scan_groups=GG)
check(d["points"] == 1, "C3: ...and a blank one")
d = fe.sentiment_for_row(srow(["Growth Z"], "Strong", "Optimistic"), VIEW, scan_groups=GG)
check(d["points"] == 1 and not any("Growth" in x for x in d["drivers"]),
      "C3: with a Curr Result word the growth scan does not count (it would count the quarter twice)")
d = fe.sentiment_for_row(srow(["Growth Z"], "Average", "Neutral"), VIEW, scan_groups=GG)
check(d["points"] == 0, "C3: 'Average' is a word too")

# --- C7 ownership from the Wrap lists, weak price, the FYI line (owner, 2026-12-26) ----------------------------
GW = {**GROUPS, "flow_buy": ["Flow X", "Wrap Funds", "Extra Funds"], "bearish": ["Bear Y", "Wrap Seller"]}


def wrow(scans=None, wrap=None, extra=None, cr="Strong", cm="Neutral"):
    return {**srow(scans, cr, cm), "wrap_scans": wrap, "wrap_extra_scans": extra}


d = fe.sentiment_for_row(wrow([], ["Wrap Funds", "Wrap Other"]), VIEW, scan_groups=GW)
check(d["label"] == "Positive" and d["points"] == 2 and d["drivers"][-1] == "Ownership buying scan: Wrap Funds (+1)",
      f"C7: a Wrap scan in Ownership buying adds +1 ({d['drivers']})")
d = fe.sentiment_for_row(wrow(None, [], ["extra funds"]), VIEW, scan_groups=GW)
check(d["points"] == 2, "C7: ...as does one in the further screens, for a stock with no StockScans scans (the US)")
d = fe.sentiment_for_row(wrow(["Flow X"], ["Wrap Funds"], ["Extra Funds", "Wrap Funds"]), VIEW, scan_groups=GW)
check(d["points"] == 2 and d["drivers"][-1] == "Ownership buying scan: Flow X, Wrap Funds, Extra Funds (+1)",
      f"C7: several lists are still one point, each name once ({d['drivers'][-1]})")
d = fe.sentiment_for_row(wrow([], ["Wrap Seller"]), VIEW, scan_groups=GW)
check(d["points"] == 0 and d["drivers"][-1] == "Ownership selling scan: Wrap Seller (-1)", "C7: Ownership selling reads them too")
d = fe.sentiment_for_row(wrow([], ["Growth Z"], None, "Pending", "Optimistic"), VIEW, scan_groups=GG)
check(d["points"] == 0, "C7: Growth reads the StockScans list only")
r_ = {**row("Neutral", ["Scan A", "Scan B"]), "wrap_scans": ["Scan C", "Scan D"], "wrap_extra_scans": ["Scan E"]}
check(cv.strength_scan_count(r_, GROUPS) == 2, "C7: ...and so does Strength: its 3 and 6 were set for that list")
check(cv.grouped_scans({"scans": ["Flow X"], "wrap_scans": ["Wrap Funds"]}, GW) == [("Ownership buying", ["Flow X"])],
      "C7: the Scans cell's hover lists its own scans only")

WEAK = [  # sentiment, scans, rs, dist -> grade, points
    ("Neutral", ["Scan A"], -10.1, 25.1, "Low", -1), ("Neutral", ["Scan A"], -10.0, 40.0, "Medium", 0),
    ("Neutral", ["Scan A"], -30.0, 25.0, "Medium", 0), ("Positive", ["Scan A"], -30.0, 60.0, "Medium", 0),
    ("Positive", ["Scan A", "Scan B", "Scan C"], -19.7, 45.0, "Medium", 1), ("Negative", None, -30.0, 60.0, "Low", -2),
    ("Neutral", None, -30.0, 60.0, "Low", -1), ("Neutral", ["Scan A"], None, 60.0, "Medium", 0),
    ("Neutral", ["Scan A"], -30.0, None, "Medium", 0)]
for sent, scans, rs, dist, want, pts in WEAK:
    d = cv.conviction_for_row(row(sent, scans, rs, dist), GROUPS)
    check(d["label"] == want and d["points"] == pts,
          f"C7: {sent}, scans {scans}, RS {rs}, {dist}% under the high -> {want} ({pts:+d}); got {d['label']} ({d['points']:+d})")
d = cv.conviction_for_row(row("Neutral", ["Scan A"], -19.7, 45.0), GROUPS)
check(d["reasons"][-1] == "Weak price: weekly RS -19.7, 45.0% under the 52-week high (-1)", f"C7: the hover's line ({d['reasons']})")
d = cv.conviction_for_row(row("Neutral", None, -19.7, 45.0), GROUPS)
check(d["reasons"] == ["Weak price: weekly RS -19.7, 45.0% under the 52-week high (-1)"],
      f"C7: a stock with no scans says it once ({d['reasons']})")
d = cv.conviction_for_row(row("Neutral", ["Scan A"], -19.7, 45.0), None, strength_count=1)
check(d["points"] == -1, "C7: a live lookup, which has the stored count and no groups, agrees")

hov = {"conviction": "Medium", "sentiment": "Neutral", "wrap_warnings": ["Warn One", "Warn Two"], "wrap_asm": "ASM Stage 1",
       "conviction_detail": {"points": 0, "reasons": []}}
check(cv.conviction_hover(hov).splitlines()[-1] == "FYI, not counted: Warn One, Warn Two, ASM Stage 1",
      f"C7: the hover names the warnings and the surveillance list, uncounted ({cv.conviction_hover(hov)!r})")
check("FYI" not in cv.conviction_hover({**hov, "wrap_warnings": [], "wrap_asm": None}), "C7: ...and nothing when there are none")

opts = cv.group_options({"A": {"scans": ["Scan A", "Scan B"], "wrap_scans": ["Wrap Funds"], "wrap_extra_scans": ["Extra Funds"]},
                         "B": None}, {"strength": ["Scan Old"], "flow_buy": ["Flow Old"]}, wrap_names=["Wrap Quiet"])
check(opts["strength"] == opts["growth"] == ["Scan A", "Scan B", "Scan Old"],
      f"C7: Settings offers Strength and Growth the StockScans scans, and what is saved there ({opts['strength']})")
check(opts["flow_buy"] == opts["bearish"] == ["Extra Funds", "Flow Old", "Scan A", "Scan B", "Scan Old", "Wrap Funds", "Wrap Quiet"],
      f"C7: ...and the ownership groups the Wrap lists too, one nobody matched included ({opts['flow_buy']})")
# A saved name must be among its group's options as it was saved: Streamlit raises on a default that is not one, and
# Settings would not open. The export can change a name's capitals, in a stock's list or in its header list.
saved = {"strength": ["Scan old"], "flow_buy": ["Funds buying"], "rating_up": ["Rate up"]}
opts = cv.group_options({"A": {"scans": ["Scan Old"], "wrap_scans": ["Rate Up"], "wrap_extra_scans": ["FUNDS buying"]}}, saved,
                        wrap_names=["Funds Buying", "Rate Up"])
check(all(n in opts[k] for k, names in saved.items() for n in names),
      f"C7: a saved name is offered as saved when the export changes its capitals ({opts['strength']}, {opts['flow_buy']})")
check(opts["flow_buy"] == ["Funds buying", "Rate up", "Scan old"], f"C7: ...once, not beside the new spelling ({opts['flow_buy']})")

# --- C8 credit ratings (owner, 2026-12-27) --------------------------------------------------------------------------
import expert_views as ev  # noqa: E402

GR = {**GROUPS, "rating_up": ["Rate Up"], "rating_down": ["Rate Down"]}
DAY0 = datetime.now(timezone.utc).date()
ago = lambda n: (DAY0 - timedelta(days=n)).isoformat()  # noqa: E731
CUT = {"material_negative": True, "category": "debt default or credit-rating downgrade", "date": ago(5), "quote": "Cut to AA",
       "check": "confirmed"}
RAISE = {"material_positive": True, "category": "credit-rating upgrade or major debt reduction", "date": ago(5), "quote": "Raised",
         "check": "confirmed"}


def rated(wrap, expert=None, **kw):
    return fe.sentiment_for_row(wrow([], wrap, **kw), VIEW, expert, DAY0, scan_groups=GR)


d = rated(["rate up"])
check(d["points"] == 2 and d["label"] == "Positive" and d["drivers"][-1] == "Credit rating up scan: rate up (+1)",
      f"C8: an upgrade scan adds +1 ({d['drivers']})")
d = rated(["Rate Down"])
check(d["points"] == 0 and d["drivers"][-1] == "Credit rating down scan: Rate Down (-1)", f"C8: a downgrade scan takes 1 off ({d['drivers']})")
check(rated([], extra=["Rate Up"])["points"] == 2, "C8: the further screens are read too")
check(rated(["Rate Up"], {"news_upside": RAISE})["points"] == 2, "C8: the same upgrade in the news and the scan is one point")
check(rated(["Rate Down"], {"news_risk": CUT})["points"] == 0, "C8: ...and so is a downgrade")
d = [rated([w], {k: {**e, "check": "unclear"}}) for w, k, e in (("Rate Up", "news_upside", RAISE), ("Rate Down", "news_risk", CUT))]
check([x["points"] for x in d] == [2, 0] and "scan: Rate Up (+1)" in d[0]["drivers"][-1] and "scan: Rate Down (-1)" in d[1]["drivers"][-1],
      f"C8: news nobody could confirm is not counted (news_confirm, 2026-12-27), so the scan's point is ({[x['drivers'] for x in d]})")
d = rated(["Rate Up"], {"news_risk": CUT})
check(d["points"] == 0 and d["drivers"][-1] == f"Credit rating up scan not counted: the news reports a downgrade, {ago(5)} (+0)",
      f"C8: a downgrade in the news overrides the upgrade scan, and the hover says so ({d['drivers']})")
for days, want in ((15, 1), (90, 1), (91, 2)):
    d = rated(["Rate Up"], {"rating_downgrade": {**CUT, "date": ago(days)}})
    check(d["points"] == want, f"C8: a downgrade {days} days ago {'still refuses' if want == 1 else 'no longer refuses'} the scan ({d['drivers']})")
check(rated([], {"rating_downgrade": {**CUT, "date": ago(20)}})["points"] == 1, "C8: the remembered downgrade counts nothing by itself")
other = {**CUT, "category": "regulatory or legal action", "date": ago(1)}
kept = ev.carry_news_risk({"news_risk": other}, {"news_risk": {**CUT, "date": ago(20)}, "as_of": "x"}, DAY0)
check(kept["rating_downgrade"]["date"] == ago(20) and kept["news_risk"] is other,
      f"C8: the job remembers a downgrade past its 14 days, and under a newer event of another kind ({kept})")
again = ev.carry_news_risk({"news_risk": None}, {**kept, "as_of": "y"}, DAY0)
check(again["rating_downgrade"]["date"] == ago(20) and again["news_risk"]["category"] == other["category"],
      "C8: ...and from night to night, the active event carried as before")
quiet = ev.carry_news_risk({"news_risk": None}, {"news_risk": {**CUT, "date": ago(20)}, "as_of": "x"}, DAY0)
check(quiet["news_risk"] is None and quiet["rating_downgrade"]["date"] == ago(20), "C8: ...an expired one is never shown as active again")
check("rating_downgrade" not in ev.carry_news_risk({"news_risk": None}, {"rating_downgrade": {**CUT, "date": ago(91)}}, DAY0),
      "C8: ...until it is over 90 days old")
newer = ev.carry_news_risk({"news_risk": {**CUT, "date": ago(2)}}, {"rating_downgrade": {**CUT, "date": ago(30)}}, DAY0)
check(newer["rating_downgrade"]["date"] == ago(2), "C8: the newest downgrade is the one kept")
opts = cv.group_options({"A": {"scans": ["Scan A"], "wrap_scans": ["Rate Up"]}}, {"rating_down": ["Rate Down"]})
check(opts["rating_up"] == opts["rating_down"] == ["Rate Down", "Rate Up", "Scan A"], f"C8: Settings offers the rating groups the Wrap lists ({opts['rating_up']})")

# --- C4 wired in --------------------------------------------------------------------------------------------
stage = {"meta": {}, "tickers": {
    "ACME.NS": {"stage": "S2 Advancing", "curr_result": "Excellent", "curr_mgmt": "Optimistic",
                "scans": ["Scan A", "Scan B", "Scan C", "Scan D", "Scan E", "Scan F"], "scan_count": 6, "uploaded": "2026-11-29"},
    "ZED.NS": {"stage": "S4 Decline", "curr_result": "Poor", "curr_mgmt": "Bearish", "scans": [], "scan_count": 0,
               "uploaded": "2026-11-29"}}}
rows = [{"ticker": "ACME.NS", "last_close": 10.0}, {"ticker": "ZED.NS", "last_close": 5.0},
        {"ticker": "QUX", "last_close": 7.0, "rs_weekly": 15.0, "week52_distance": 2.0}]
sd.apply_view_fields_to_rows(rows, {}, {}, set(), stage, scan_groups=GROUPS)
by = {r["ticker"]: r for r in rows}
check(by["ACME.NS"]["conviction"] == "High" and by["ZED.NS"]["conviction"] == "Low" and by["QUX"]["conviction"] == "High",
      f"C4: rows carry the grade ({[(r['ticker'], r['conviction']) for r in rows]})")
check(by["ACME.NS"]["conviction_detail"]["points"] == 3, "C4: ...and its parts")
check((by["ACME.NS"]["strength_scans"], by["ZED.NS"]["strength_scans"], by["QUX"]["strength_scans"]) == (6, 0, None),
      "C4: Strength Scans is the count of strength scans (0 when scanned with none, blank when not scanned)")
rows_ng = [{"ticker": "ACME.NS", "last_close": 10.0}]
sd.apply_view_fields_to_rows(rows_ng, {}, {}, set(), stage, scan_groups={})
check(rows_ng[0]["strength_scans"] is None, "C4: ...and blank before any strength scan is chosen")
check(cv.grouped_scans({"scans": ["Scan A", "Flow X", "Growth Z", "Other", "Bear Y"]}, GG)
      == [("Strength", ["Scan A"]), ("Ownership buying", ["Flow X"]), ("Ownership selling", ["Bear Y"]),
          ("Growth", ["Growth Z"]), ("Not counted", ["Other"])],
      "C4: the Scans hover groups names in the Settings groups' order, then the rest as Not counted")

metrics = sd.get_filterable_metrics(dict(sd.DEFAULT_SETTINGS))
check(metrics.get("Strength Scans") == "strength_scans" and "strength_scans" not in filters.CATEGORICAL_METRICS,
      "C4: Strength Scans is a numeric filter and alert metric")
check(metrics.get("Conviction") == "conviction" and filters.CATEGORICAL_METRICS["conviction"] == cv.CONVICTION_VALUES,
      "C4: Conviction is a dropdown filter and alert metric, best first")
cond = {"metric_a": "conviction", "operator": "in", "compare_type": "value", "value": ["High"]}
check(filters.passes_filter(by["ACME.NS"], cond) and not filters.passes_filter(by["ZED.NS"], cond),
      "C4: a filter or alert rule on Conviction works")

import market_api  # noqa: E402
import publish_market  # noqa: E402

snap = {"generated_at": "2026-11-29T05:00:00+00:00", "per_market": {"wl1": [
    {"ticker": "ACME.NS", "company_name": "Acme", "last_close": 10.0},
    {"ticker": "QUX", "company_name": "Qux", "last_close": 7.0, "rs_weekly": 15.0, "week52_distance": 2.0,
     "sentiment": "Positive", "conviction": "High"}]}}
recs = {r["ticker"]: r for r in publish_market.screener_records(
    snap, {}, {}, {**sd.DEFAULT_SETTINGS, "scan_groups": GROUPS}, stage=stage)}
check(recs["ACME.NS"]["metrics"].get("conviction") == "High"
      and market_api.select_groups(recs["ACME.NS"], ["trend"])["trend"].get("conviction") == "High",
      "C4: the publish recomputes Conviction with the upload and Claude chat's trend group carries it")
check(any(c["field"] == "conviction" and c["group"] == "trend" for c in market_api.catalog(dict(sd.DEFAULT_SETTINGS))),
      "C4: Conviction is in the published catalog with its definition")

# --- C5 the rendered table and Settings ---------------------------------------------------------------------
APP = tempfile.mkdtemp(prefix="conviction_")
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

TICKERS = ["ACME.NS", "ZED.NS", "MID.NS"]
# MID.NS (review, 2026-11-29): Medium (Sentiment Neutral, 3 strength scans) with a strength scan whose name has "High"
# in it, which the hover lists; colouring matched against the whole cell painted it High.
stage["tickers"]["MID.NS"] = {"stage": "S2 Advancing", "curr_result": "Average", "curr_mgmt": "Neutral",
                              "scans": ["Scan High Q", "Scan A", "Scan B"], "scan_count": 3, "uploaded": "2026-11-29"}
GROUPS_R = {**GROUPS, "strength": GROUPS["strength"] + ["Scan High Q"]}
json.dump({"wl1": {"label": "List 1", "benchmark": "^CRSLDX"}}, open("markets.json", "w"))
json.dump({"wl1": TICKERS}, open("watchlist.json", "w"))
json.dump({"all_invested": ["wl1"], "all_watchlist": ["wl1"]}, open("watchlist_groups.json", "w"))
json.dump({t: {"index": "Nifty 500", "benchmark": "^CRSLDX"} for t in TICKERS}, open("ticker_index.json", "w"))
json.dump(stage, open("stage_analysis.json", "w"))
json.dump({"scan_groups": GROUPS_R}, open("settings.json", "w"))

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


def render():
    at = AppTest.from_file(os.path.join(APP, "app.py"), default_timeout=600)
    at.session_state["authenticated"] = True
    at.run()
    return at


# The owner's layout (column_layout.py, 2026-12-20) is applied once to any saved layout; marked as applied here so
# these renders test this check's own one-time placement (checks/test_column_layout_122026.py tests the layout).
json.dump({"layout_121926_applied": True, "thesis_122026_added": True}, open("column_prefs.json", "w"))
at = render()
check(not at.exception, f"C5: the app renders ({[str(e.value)[:200] for e in at.exception]})")
html = next((b.value for b in at.markdown if "<table" in b.value), "")
heads = [re.sub(r"<[^>]+>", "", h).strip() for h in re.findall(r"<th[^>]*>(.*?)</th>", html, re.S)]
i_et = next((i for i, h in enumerate(heads) if h.startswith("Expert Take")), None)
check(i_et is not None and heads[i_et + 1].startswith("Conviction"), f"C5: Conviction follows Expert Take ({heads[:8]})")


def cell(ticker, col):
    tr = next((r for r in re.findall(r"<tr>(.*?)</tr>", html, re.S) if re.search(rf">{re.escape(ticker)}<", r)), "")
    cells = re.findall(r"<td[^>]*>.*?</td>", tr, re.S)
    return cells[col] if col is not None and col < len(cells) else ""


css = {}
for sel, body in re.findall(r"([#\w,\s]+)\{([^}]*)\}", html.split("</style>")[0]):
    m = re.search(r"(?<![-\w])color:\s*(#[0-9a-fA-F]{6})", body)
    if m:
        for one in sel.split(","):
            css[one.strip().lstrip("#")] = m.group(1).lower()


def color_of(c):
    m = re.search(r'id="(T_\w+_row\d+_col\d+)"', c)
    return css.get(m.group(1)) if m else None


acme = cell("ACME.NS", (i_et or 0) + 1)
zed = cell("ZED.NS", (i_et or 0) + 1)
check(">High<" in acme.replace("</summary>", "<") or "High</summary>" in acme, f"C5: ACME reads High ({acme[:160]})")
check("6 strength scan(s) (+2)" in acme.replace("&#10;", "\n"), "C5: the hover lists the parts")
check("↳ " in acme.replace("&#10;", "\n"), f"C6: the rendered hover names Sentiment's parts under its line ({acme[:300]})")
et_acme = cell("ACME.NS", i_et or 0)
mid = cell("MID.NS", (i_et or 0) + 1)
check("Medium</summary>" in mid and "Scan High Q" in mid and color_of(mid) == "#9a7d0a",
      f"C6: a Medium cell whose hover names a 'High' scan is coloured Medium, by its label ({color_of(mid)})")
check("· Conviction High ·" in et_acme, f"C6: the rendered Expert Take hover names Conviction ({et_acme[:300]})")
check(color_of(acme) == "#1e8449" and color_of(zed) == "#c0392b", f"C5: High green, Low red ({color_of(acme)}, {color_of(zed)})")
check(json.load(open("column_prefs.json")).get("conviction_added") is True, "C5: the placement is recorded")
i_sc = next((i for i, h in enumerate(heads) if h.startswith("Scan Count")), None)
check(i_sc is not None and heads[i_sc + 1].startswith("Strength Scans"), "C5: Strength Scans follows Scan Count")
ss_a, ss_z = cell("ACME.NS", (i_sc or 0) + 1), cell("ZED.NS", (i_sc or 0) + 1)
check(">6<" in ss_a and color_of(ss_a) == "#1e8449" and ">0<" in ss_z and color_of(ss_z) == "#7f8c8d"
      and color_of(cell("ACME.NS", i_sc)) is None,
      f"C5: Strength Scans carries the bands (6 dark green, 0 grey); Scan Count is plain ({color_of(ss_a)}, {color_of(ss_z)})")
sc_cell = cell("ACME.NS", i_sc - 1).replace("&#10;", "\n") if i_sc else ""
check("Strength: Scan A, Scan B" in sc_cell, f"C5: the Scans hover is grouped ({sc_cell[:200]})")

old_order = ["company_name", "expert_take", "trend", "scans", "scan_count", "pct_change_1d"]
json.dump({"layout_121926_applied": True, "thesis_122026_added": True, "order": old_order, "stage_columns_added": True, "stage_vol_added": True,
           "stage_export_columns_added": True}, open("column_prefs.json", "w"))
at = render()
order = json.load(open("column_prefs.json"))["order"]
check(order[:3] == ["company_name", "expert_take", "conviction"] and order.count("conviction") == 1,
      f"C5: a layout saved before it gets Conviction once, right after Expert Take ({order[:6]})")
check(order[order.index("scan_count") + 1] == "strength_scans" and order.count("strength_scans") == 1,
      f"C5: ...and Strength Scans once, right after Scan Count ({order})")
picker = next(m for m in at.sidebar.multiselect if m.label == "Columns to show")
picker.set_value([v for v in picker.value if v != "Conviction"])
at.run()
at2 = render()
check("conviction" not in json.load(open("column_prefs.json"))["order"], "C5: hidden on purpose, it stays hidden")

app_src = open(os.path.join(APP, "app.py")).read()
check("set_scan_group_" in app_src and '"scan_groups": normalize_scan_groups(scan_group_picks)' in app_src
      and "35{'abcdef'[_i]}" in app_src
      and "A scan can be in one group only" in app_src,
      "C5: the Settings dialog has the Scan groups panel, saves it, and refuses a scan in two groups")
check("scan_group_options(" in app_src and "_group_choices[_k]" in app_src, "C7: the panel offers each group its own choices")

os.chdir(REPO)
shutil.rmtree(APP, ignore_errors=True)

# --- C6: the hovers say why -----------------------------------------------------------------------------------------
import expert_views as ev  # noqa: E402

h = cv.conviction_hover({"conviction": "High", "sentiment": "Positive",
                         "conviction_detail": {"points": 3, "reasons": ["Sentiment Positive (+1)",
                                                                        "6 strength scan(s) (+2): Scan A"]},
                         "sentiment_detail": {"basis": "export", "points": 3,
                                              "drivers": ["Results Excellent (+2)", "Management Optimistic (+0)",
                                                          "Ownership buying scan: Scan F (+1)"]}})
check(h.split("\n") == ["Conviction High (+3):", "• Sentiment Positive (+1)",
                        "   ↳ Results Excellent (+2); Management Optimistic (+0); Ownership buying scan: Scan F (+1) = +3",
                        "• 6 strength scan(s) (+2): Scan A"], f"C6: export basis: Sentiment's parts and total under its line ({h!r})")
h = cv.conviction_hover({"conviction": "Medium", "sentiment": "Neutral",
                         "conviction_detail": {"points": 1, "reasons": ["4 strength scan(s) (+1): Scan A"]},
                         "sentiment_detail": {"basis": "export", "points": 1, "drivers": ["Results Strong (+1)",
                                                                                          "Management Neutral (+0)"]}})
check(h.split("\n")[1:3] == ["• Sentiment Neutral (+0)", "   ↳ Results Strong (+1); Management Neutral (+0) = +1"],
      f"C6: a Neutral Sentiment adds nothing but is listed, with why ({h!r})")
h = cv.conviction_hover({"conviction": "High", "sentiment": "Positive",
                         "conviction_detail": {"points": 2, "reasons": ["Sentiment Positive (+1)", "Weekly RS +4.0, 8.0% under the 52-week high (+1)"]},
                         "sentiment_detail": {"basis": "ai", "drivers": ["Guidance raised (+15)"]}})
check("   ↳ AI rule: Guidance raised (+15)" in h.split("\n"), f"C6: AI basis says so ({h!r})")
h = cv.conviction_hover({"conviction": "Low", "sentiment": "Negative",
                         "conviction_detail": {"points": -1, "reasons": ["Sentiment Negative (-1)", "0 strength scan(s) (+0)"]}})
check(h.split("\n") == ["Conviction Low (-1):", "• Sentiment Negative (-1)", "• 0 strength scan(s) (+0)"],
      f"C6: no Sentiment detail, no extra line ({h!r})")
check(cv.conviction_hover({}) == "" and cv.conviction_hover(None) == "", "C6: no grade, no hover")

_ok = True
for stage in ev.STAGES:
    for ta in ("Bullish Signal", "Maintain/Add", "Wait/Watch", "Momentum Fading", "Be Cautious", "Exit"):
        for d in (1.0, 8.0, -6.0):
            base = {"stage": stage, "ta_rules": ta, "stage_mom": "Strong ↑", "last_close": 100 * (1 + d / 100), "ema10": 100,
                    "rs_weekly": 20.0, "week52_distance": 5.0}
            plain = ev.decide_expert_verdict(base, "Positive")
            for grade in ("High", "Medium", "Low"):
                v, rs = ev.decide_expert_verdict(dict(base, conviction=grade), "Positive")
                ctx = rs[-1]
                if v != plain[0] or f"Sentiment Positive · Conviction {grade} · CE" not in ctx:
                    _ok = False
                    check(False, f"C6: {stage} + {ta} + {grade}: verdict {v} vs {plain[0]}, context {ctx}")
            if "Conviction" in plain[1][-1]:
                _ok = False
                check(False, f"C6: a row without Conviction names none ({plain[1][-1]})")
check(_ok, "C6: Expert Take's context names Conviction after Sentiment; it never changes the verdict (every Stage x TA x 10W)")

# The live lookup's path (market_lookup: stored Strength Scans count, no groups) grades exactly as the dashboard's.
_g = {"strength": [f"S{i}" for i in range(8)], "flow_buy": ["F"], "bearish": ["B"], "growth": ["G"]}
_same = True
for _sent in ("Positive", "Neutral", "Negative", "Unknown", None):
    for _k in range(0, 9):
        for _scanned in (True, False):
            for _rs, _dist in ((15.0, 2.0), (3.0, 8.0), (-4.0, 30.0), (None, None)):
                _r = {"sentiment": _sent, "rs_weekly": _rs, "week52_distance": _dist}
                if _scanned:
                    _r |= {"scans": [f"S{i}" for i in range(_k)] + ["F", "X"], "scan_count": _k + 2}
                a = cv.conviction_for_row(_r, _g)
                b = cv.conviction_for_row(_r, None, strength_count=a["strength_scans"])
                if (a["label"], a["points"], a["basis"], a["strength_scans"]) != (b["label"], b["points"], b["basis"], b["strength_scans"]):
                    _same = False
                    check(False, f"C6: stored-count path differs for {_r}: {a} vs {b}")
check(_same, "C6: a stored Strength Scans count grades exactly as the scan groups do (every Sentiment x count x RS)")

print("FAILURES:", fails)
sys.exit(fails)
