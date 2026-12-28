"""Sentiment, Conviction and Expert Take against an independent reference (owner, 2026-11-29).

The three rules are written out a second time here, from the owner's rules as stated (AGENTS.md, the glossary), not
from the code, and both versions judge the same seeded random cases: every result / management word (and Pending,
blank, unknown), every AI signal with and without its quote, named firms and rating sites, news events inside and
outside the 14-day window, every scan group (mixed case, overlapping groups, no groups), weekly RS and the 52-week
distance on their boundaries, every Stage x TA Rules x Stage Mom, and closes on and just past the 5% limits round the 10W EMA.

  R1  the code and the reference agree on every case: Sentiment's basis, label and points; Conviction's grade, points
      and Strength Scans; Expert Take's verdict and its label -- and Conviction from a stored Strength Scans count (Claude chat's live
      recompute) is the same grade as from the scan groups
  R2  the cases reach every branch (each label on both Sentiment bases, both Conviction bases, every verdict, the
      guidance cap, news, the growth and ownership-selling scans)
      Since 2026-12-27 also the rules of 2026-12-26 (the ownership groups in the Wrap lists, the weak-price point) and the
      credit-rating scans against a downgrade the news reported
  R3  the comparison is not blind: a bug planted in the reference (a cut-off moved, the cap removed, a window
      widened...) is caught, one by one
  R4  Expert Take never depends on Sentiment or Conviction

Offline: invented scan names, no data files, no network. Only two older helpers are shared with the code: the AI
view's guard (_validate_sentiment: freshness, the quarter check) and the named-firm filter's list of rating sites.
"""

import random
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import conviction as cv  # noqa: E402
import expert_views as ev  # noqa: E402
import fundamentals_eval as fe  # noqa: E402

fails = 0


def check(ok, label):
    global fails
    print(("PASS " if ok else "FAIL ") + label)
    if not ok:
        fails += 1


# --- The reference: the owner's rules, written out again ------------------------------------------------------------
RESULT = {"Excellent": 2, "Strong": 1, "Average": 0, "Neutral": 0, "Weak": -1, "Poor": -2}
MGMT = {"Bullish": 2, "Neutral": 0, "Cautious": -1, "Bearish": -2, "Poor": -2}      # Optimistic is RULES["optimistic"]
UPSIDES = {"very large order or contract win", "major capacity expansion or new plant commissioned",
           "key regulatory or product approval", "transformative acquisition or partnership",
           "credit-rating upgrade or major debt reduction"}
BIG_SHOCKS = {"plant or operations disruption", "accident, fire or safety incident", "fraud or accounting irregularities",
              "debt default or credit-rating downgrade", "lost major contract or customer"}
RISKS = BIG_SHOCKS | {"regulatory or legal action", "management or auditor exit", "dilution or a large capital raise",
                      "promoter or insider selling or pledging"}
# The rule's numbers, in one place so R3 can move one at a time.
RULES = {"cutoff": 2, "guidance": 2, "cap": 2, "window": 14, "outlook_needs_blank_mgmt": True,
         "growth_needs_blank_result": True, "shocks_only": True, "strength_one": 3, "strength_two": 6,
         "proxy_one": (0.0, 10.0), "proxy_two": (10.0, 5.0), "high_at": 2, "low_at": -1,
         "rs_min": 10.0, "high": 15.0, "under": 5.0, "add": 5.0, "wait_is_hold": False, "fading_is_hold": False, "s1_waits": True, "s4_turn": (),
         "weak": (-10.0, 25.0), "wrap_lists": True, "rating_memory": 90, "optimistic": 0}


def _low(x):
    return x.strip().lower() if isinstance(x, str) else ""


def _named(firm):
    return (isinstance(firm, str) and not fe._field_is_placeholder(firm)
            and not any(s in firm.lower() for s in fe.NON_ANALYST_SOURCES))


def _event_on(e, flag, cats, today, P, window=None):
    e = e or {}
    if e.get(flag) is not True or e.get("category") not in cats or not str(e.get("quote") or "").strip():
        return False
    try:
        day = date.fromisoformat(str(e.get("date"))[:10])
    except ValueError:
        return False
    return 0 <= (today - day).days <= (P["window"] if window is None else window)


def _group_of(groups):
    out = {}
    for key in ("strength", "flow_buy", "bearish", "growth", "rating_up", "rating_down"):          # first group wins, as Settings allows one
        for name in (groups or {}).get(key) or []:
            out.setdefault(str(name).strip().lower(), key)
    return out


def ref_sentiment(row, view, expert, groups, today, P=RULES):
    r, m = RESULT.get(row.get("curr_result")), {**MGMT, "Optimistic": P["optimistic"]}.get(row.get("curr_mgmt"))
    ai_label, flag = fe._validate_sentiment(view or {})
    if r is None and m is None:
        return "ai", ai_label, None
    v = view or {}
    pts = (r or 0) + (m or 0)
    if flag not in ("STALE", "STALE_QUARTER", "NO_DATA"):
        if _named(v.get("analyst_firm")) and v.get("analyst_check") == "confirmed":
            pts += {"upgrade": 1, "downgrade": -1}.get(_low(v.get("analyst_action")), 0)
        if m is None or not P["outlook_needs_blank_mgmt"]:
            g = {"raised": P["guidance"], "lowered": -P["guidance"]}.get(_low(v.get("guidance_change")), 0)
            if v.get("guidance_consensus_quote"):
                g += {"above": 1, "below": -1}.get(_low(v.get("guidance_vs_consensus")), 0)
            pts += max(-P["cap"], min(P["cap"], g))
            if v.get("outlook_quote"):
                pts += {"improving": 1, "cautious": -1}.get(_low(v.get("outlook_tone")), 0)
        if r is None:
            pts += {"beat": 1, "miss": -1}.get(_low(v.get("results_vs_estimate")), 0)
    e = expert or {}
    # Owner, 2026-12-27: a news event or a broker change counts only once a second question has confirmed it.
    sure = lambda x: x["check"] == "confirmed"  # noqa: E731
    if _event_on(e.get("news_upside"), "material_positive", UPSIDES, today, P) and sure(e["news_upside"]):
        pts += 1
    risk = e.get("news_risk")
    if _event_on(risk, "material_negative", RISKS, today, P) and (risk["category"] in BIG_SHOCKS or not P["shocks_only"]) and sure(risk):
        pts -= 1
    g = _group_of(groups)
    mine = {g.get(str(s).strip().lower()) for s in (row.get("scans") or []) if isinstance(s, str)}
    lists = ("scans", "wrap_scans", "wrap_extra_scans") if P["wrap_lists"] else ("scans",)
    anywhere = {g.get(str(s).strip().lower()) for k in lists for s in (row.get(k) or []) if isinstance(s, str)}
    pts += 1 if "flow_buy" in anywhere else 0
    pts -= 1 if "bearish" in anywhere else 0
    # Credit rating (owner, 2026-12-27): +1 / -1, never on top of the same change already counted as news, and an
    # upgrade scan is ignored while the news holds a downgrade from the scan's own 90 days.
    cut = "debt default or credit-rating downgrade"
    counted_cut = _event_on(risk, "material_negative", {cut}, today, P) and sure(risk)
    counted_up = (_event_on(e.get("news_upside"), "material_positive", {"credit-rating upgrade or major debt reduction"}, today, P)
                  and sure(e["news_upside"]))
    known_cut = any(_event_on(x, "material_negative", {cut}, today, P, P["rating_memory"]) and x.get("check") != "wrong"
                    for x in (risk, e.get("rating_downgrade")))
    pts -= 1 if "rating_down" in anywhere and not counted_cut else 0
    pts += 1 if "rating_up" in anywhere and not known_cut and not counted_up else 0
    pts += 1 if "growth" in mine and (r is None or not P["growth_needs_blank_result"]) else 0
    label = "Positive" if pts >= P["cutoff"] else ("Negative" if pts <= -P["cutoff"] else "Neutral")
    return "export", label, pts


def ref_conviction(row, sentiment, groups, P=RULES):
    pts = {"Positive": 1, "Negative": -1}.get(sentiment, 0)
    g = _group_of(groups)
    if row.get("scan_count") is not None and "strength" in g.values():
        n = sum(1 for s in (row.get("scans") or []) if isinstance(s, str) and g.get(s.strip().lower()) == "strength")
        pts += 2 if n >= P["strength_two"] else (1 if n >= P["strength_one"] else 0)
        count = n
    else:
        rs, dist = row.get("rs_weekly"), row.get("week52_distance")
        if all(isinstance(x, (int, float)) and not isinstance(x, bool) and x == x for x in (rs, dist)):
            if rs > P["proxy_two"][0] and dist <= P["proxy_two"][1]:
                pts += 2
            elif rs > P["proxy_one"][0] and dist <= P["proxy_one"][1]:
                pts += 1
        count = None
    rs, dist = row.get("rs_weekly"), row.get("week52_distance")
    if all(isinstance(x, (int, float)) and not isinstance(x, bool) and x == x for x in (rs, dist)):
        pts -= 1 if rs < P["weak"][0] and dist > P["weak"][1] else 0
    label = "High" if pts >= P["high_at"] else ("Low" if pts <= P["low_at"] else "Medium")
    return label, pts, count


def ref_expert(row, P=RULES):
    """(verdict word, label)."""
    stage, ta, mom = row.get("stage"), row.get("ta_rules"), row.get("stage_mom")
    if stage not in ("S1 Accumulation", "S2 Advancing", "S3 Distribution", "S4 Decline"):
        return "PENDING", "Pending"
    s = stage[:2]
    c, e = row.get("last_close"), row.get("ema10")
    d = round((c / e - 1) * 100, 4) if isinstance(c, (int, float)) and isinstance(e, (int, float)) and e else None
    rs, off = row.get("rs_weekly"), row.get("week52_distance")
    known = all(isinstance(x, (int, float)) and not isinstance(x, bool) and x == x for x in (rs, off))
    # Owner, 2026-12-28 (the labels) over 2026-12-27. Written as the table reads, not in the code's order: what is a
    # warning, what is a buy and whether to add or wait, and what a Hold waits for.
    turning_base = s == "S1" and mom in ("Accelerating", "Recovering")
    if s == "S4" or (ta in ("Exit", "Be Cautious") and not (turning_base and P["s1_waits"])):
        return ("HOLD", "Hold · Don't add") if s == "S4" and ta in P["s4_turn"] else ("CAUTION", "Caution")
    if s == "S3":
        return "HOLD", "Hold · Don't add"
    if s == "S1":
        return ("ACCUMULATE", "Accumulate · Add") if ta == "Bullish Signal" else ("HOLD", "Hold · Wait for breakout")
    strong = known and rs > P["rs_min"] and off <= P["high"] and ta in ("Maintain/Add", "Wait/Watch", "Momentum Fading")
    if P["fading_is_hold"] and ta == "Momentum Fading":
        strong = False
    near_or_above = d is not None and d >= -P["under"]
    # A breakout with no 10W EMA to measure is still one, to wait on; a strong stock without one is not judged.
    if (ta == "Bullish Signal" and d is None) or ((strong or ta == "Bullish Signal") and near_or_above):
        stretched = d is None or d > P["add"]
        if stretched and P["wait_is_hold"]:
            return "HOLD", "Hold · Wait for strength"
        return "ACCUMULATE", "Accumulate · Wait" if stretched else "Accumulate · Add"
    return "HOLD", "Hold · Wait for strength"


# --- The cases -------------------------------------------------------------------------------------------------------
NOW = datetime.now(timezone.utc)
TODAY = NOW.date()
FRESH, STALE = NOW.strftime("%Y-%m-%d %H:%M"), (NOW - timedelta(days=9)).strftime("%Y-%m-%d %H:%M")
GROUPS = {"strength": ["Scan A", "Scan B", "Scan C", "Scan D", "Scan E", "Scan F", "Scan G", "Twice"],
          "flow_buy": ["Flow X", "twice"], "bearish": ["Bear Y"], "growth": ["Grow Z", " grow w "],
          "rating_up": ["Rate Up"], "rating_down": ["Rate Down"]}
SCANS = ["Scan A", "scan b", "SCAN C", "Scan D", "Scan E", "Scan F", "Scan G", "Flow X", "FLOW X", "Bear Y", "Grow Z",
         "Grow W", "Twice", "Other Q"]
WRAP = ["Flow X", "bear y", "Grow Z", "Scan A", "Rate Up", "RATE UP", "Rate Down", "Other W"]


CHECKS = ["confirmed", "confirmed", "wrong", "unclear", None]


def cases(n, seed):
    rng = random.Random(seed)
    pick = rng.choice

    def event(kind):
        day = (TODAY - timedelta(days=pick([0, 3, 14, 15, 40, 90, 91]))).isoformat()
        if kind == "up":
            return {"news_upside": {"material_positive": pick([True, True, False]),
                                    "category": pick(sorted(UPSIDES) + ["made up"]), "date": pick([day, day, "bad-date"]),
                                    "quote": pick(["q", "", None]), "check": pick(CHECKS)}}
        if kind == "risk":
            return {"news_risk": {"material_negative": pick([True, True, False]), "category": pick(sorted(RISKS)),
                                  "date": day, "quote": pick(["q", "q", ""]), "check": pick(CHECKS)}}
        if kind == "cut":                                          # the downgrade the job remembers for the scan's 90 days
            return {"rating_downgrade": {"material_negative": True, "category": "debt default or credit-rating downgrade",
                                         "date": day, "quote": "q"}}
        return {}

    for _ in range(n):
        row = {"curr_result": pick(["Excellent", "Strong", "Average", "Neutral", "Weak", "Poor", "Pending", None, "Odd"]),
               "curr_mgmt": pick(["Bullish", "Optimistic", "Neutral", "Cautious", "Bearish", "Poor", None, "Odd"]),
               "prev_result": pick(["Strong", "Weak", None]), "prev_mgmt": pick(["Bullish", None])}
        if rng.random() < 0.8:
            row["scans"] = rng.sample(SCANS, rng.randint(0, 9))
            row["scan_count"] = len(row["scans"])
        for key in ("wrap_scans", "wrap_extra_scans"):
            if rng.random() < 0.6:
                row[key] = rng.sample(WRAP, rng.randint(0, 3))
        view = {"sentiment": pick(["Positive", "Negative", "Neutral", "Unknown"]), "as_of": pick([FRESH, FRESH, FRESH, STALE]),
                "earnings_summary": pick(["Q2 PAT +30% YoY, EPS 12", "N/A"]),
                "future_guidance": pick(["FY guidance raised to 20%", "N/A"]),
                "analyst_coverage": pick(["Upgrade by Acme Securities", "N/A"]),
                "quarter_verified": pick([True, True, True, False, None]),
                "guidance_change": pick(["raised", "Lowered", "maintained", None, " RAISED "]),
                "guidance_vs_consensus": pick(["above", "below", "inline", None]),
                "guidance_consensus_quote": pick(["q", None, ""]),
                "outlook_tone": pick(["improving", "cautious", "steady", None]), "outlook_quote": pick(["q", None]),
                "analyst_action": pick(["upgrade", "downgrade", "reiterate", None]),
                "analyst_firm": pick(["Acme Securities", "Zacks Rank", "N/A", None, "TipRanks"]), "analyst_check": pick(CHECKS),
                "results_vs_estimate": pick(["beat", "miss", "inline", None])}
        if rng.random() < 0.1:
            view = {}
        expert = {**event(pick(["up", "risk", "none"])), **event(pick(["up", "risk", "none"])),
                  **event(pick(["cut", "none", "none"]))}
        prices = {"rs_weekly": pick([15.0, 10.0, 10.0001, 0.0, 0.0001, -3.0, -10.0, -10.0001, -30.0, None, float("nan"), True]),
                  "week52_distance": pick([0.0, 5.0, 5.0001, 10.0, 10.0001, 25.0, 25.0001, 30.0, None])}
        groups = GROUPS if rng.random() < 0.85 else pick([{}, None, {"strength": []}, {"flow_buy": ["Flow X"]}])
        # Stage 2 on Maintain/Add is drawn often: the strong-stock test has four limits, and each needs cases on both sides.
        chart = {"stage": pick(["S2 Advancing"] * 4 + ["S1 Accumulation", "S2 Advancing", "S3 Distribution", "S4 Decline", "Unknown", None, "S2"]),
                 "ta_rules": pick(["Maintain/Add"] * 3 + ["Bullish Signal", "Maintain/Add", "Wait/Watch", "Momentum Fading", "Be Cautious", "Exit", None]),
                 "stage_mom": pick(["Accelerating", "Recovering", "Losing momentum", "Declining", "Strong ↑", None]),
                 "ema10": pick([100.0] * 6 + [0, None]),
                 "last_close": pick([105.0, 95.0, 105.0001, 94.9999, 100.0, 110.0, 80.0, 94.5, 106.0, None])}
        # Expert Take's own strength numbers, so that a strong S2 stock is common enough to test every edge of the rule.
        strength = {"rs_weekly": pick([30.0, 15.0, 10.0001, 10.0, 7.0, -5.0, None, float("nan"), True]),
                    "week52_distance": pick([0.0, 5.0, 15.0, 15.0001, 18.0, 40.0, None])}
        yield row, view, expert, prices, groups, chart, strength


# How each branch of the Expert Take rule opens its reason: every one must be reached.
EXPERT_BRANCHES = ("S1 base breakout", "S1 base turning", "S1 basing", "Exit signal in S2", "Trend cracking in S1",
                   "S4 with TA turning up", "S4 decline", "S2 breakout", "S2 breakout, stretched", "S2 breakout, distance", "S2 strong stock:",
                   "S2 strong stock, stretched", "S2, not strong", "S2, 5.0% under", "S2, 20.0% under", "S2, distance",
                   "S2, TA Rules unknown", "S3 topping")
EXPERT_LABELS = ("Accumulate · Add", "Accumulate · Wait", "Hold · Wait for strength", "Hold · Wait for breakout", "Hold · Don't add",
                 "Caution", "Pending")


def compare(n, seed, P=RULES, cover=None):
    """How many cases the code and the reference (with rules P) disagree on, by rule, and one example of each."""
    bad, example = {}, {}
    for row, view, expert, prices, groups, chart, strength in cases(n, seed):
        d = fe.sentiment_for_row(row, view, expert, TODAY, scan_groups=GROUPS)
        want = ref_sentiment(row, view, expert, GROUPS, TODAY, P)
        if (want[0], want[1]) != (d["basis"], d["label"]) or (want[0] == "export" and want[2] != d["points"]):
            bad["sentiment"] = bad.get("sentiment", 0) + 1
            example.setdefault("sentiment", (row, view, expert, want, (d["basis"], d["label"], d["points"])))
        crow = dict(row, sentiment=d["label"], **prices)
        c = cv.conviction_for_row(crow, groups)
        if (c["label"], c["points"], c["strength_scans"]) != ref_conviction(crow, d["label"], groups, P):
            bad["conviction"] = bad.get("conviction", 0) + 1
            example.setdefault("conviction", (crow, groups, ref_conviction(crow, d["label"], groups, P), c))
        c2 = cv.conviction_for_row(crow, None, strength_count=c["strength_scans"])
        if (c2["label"], c2["points"]) != (c["label"], c["points"]):
            bad["conviction from a stored count"] = bad.get("conviction from a stored count", 0) + 1
        chart = {**chart, **strength}
        erow = dict(chart, sentiment=d["label"], conviction=c["label"])
        got, why = ev.decide_expert_verdict(erow, d["label"])
        action = ev.expert_take_for_row(erow, {}).get("label")
        if (got, action) != ref_expert(erow, P):
            bad["expert take"] = bad.get("expert take", 0) + 1
            example.setdefault("expert take", (erow, ref_expert(erow, P), (got, action)))
        if ev.decide_expert_verdict(dict(chart), None)[0] != got or ev.expert_take_for_row(dict(chart), {}).get("label") != action:
            bad["expert take moved by sentiment/conviction"] = bad.get("expert take moved by sentiment/conviction", 0) + 1
        if cover is not None:
            for k in (f"sentiment {d['basis']} {d['label']}", f"conviction {c['basis']} {c['label']}", f"expert {got}", f"label {action}"):
                cover[k] = cover.get(k, 0) + 1
            for k in EXPERT_BRANCHES:
                cover[k] = cover.get(k, 0) + why[0].startswith(k)
            for k, hit in (("guidance capped", any("capped" in x for x in d["drivers"])), ("news", bool(d["news"])),
                           ("growth scan", any(x.startswith("Growth scan") for x in d["drivers"])),
                           ("rating up", any(x.startswith("Credit rating up scan") and x.endswith("(+1)") for x in d["drivers"])),
                           ("rating down", any(x.startswith("Credit rating down scan") for x in d["drivers"])),
                           ("rating up refused", any("not counted" in x for x in d["drivers"])),
                           ("weak price", any(x.startswith("Weak price") for x in c["reasons"])),
                           ("ownership selling", any(x.startswith("Ownership selling") for x in d["drivers"]))):
                cover[k] = cover.get(k, 0) + hit
    return bad, example


# --- R1, R2, R4 ------------------------------------------------------------------------------------------------------
N = 40_000
cover = {}
bad, example = compare(N, 20261129, cover=cover)
for rule in ("sentiment", "conviction", "conviction from a stored count", "expert take"):
    check(rule not in bad, f"R1: {rule}: the code and the reference agree on all {N} cases"
          + (f" -- {bad[rule]} differ, e.g. {str(example.get(rule))[:500]}" if rule in bad else ""))
needed = [f"sentiment {b} {lab}" for b in ("export", "ai") for lab in ("Positive", "Neutral", "Negative")] \
    + ["sentiment ai Unknown"] + [f"conviction {b} {g}" for b in ("scans", "price") for g in ("High", "Medium", "Low")] \
    + [f"expert {v}" for v in ("ACCUMULATE", "HOLD", "CAUTION", "PENDING")] \
    + [f"label {x}" for x in EXPERT_LABELS] + list(EXPERT_BRANCHES) + ["guidance capped", "news", "growth scan", "ownership selling", "rating up", "rating down", "rating up refused",
       "weak price"]
thin = [k for k in needed if cover.get(k, 0) < 50]
check(not thin, f"R2: the cases reach every branch at least 50 times ({thin or 'all reached'})")
check("expert take moved by sentiment/conviction" not in bad, "R4: Expert Take's verdict never depends on Sentiment or Conviction")

# --- R3 the comparison is not blind ----------------------------------------------------------------------------------
PLANTED = {
    "cut-off at +/-3": {"cutoff": 3},
    "no guidance cap": {"cap": 99},
    "outlook and guidance counted beside Curr Mgmt": {"outlook_needs_blank_mgmt": False},
    "growth scans counted beside Curr Result": {"growth_needs_blank_result": False},
    "every news risk counted": {"shocks_only": False},
    "a 15-day news window": {"window": 15},
    "5 strength scans for +2": {"strength_two": 5},
    "the proxy's +2 within 6%": {"proxy_two": (10.0, 6.0)},
    "Low at 0": {"low_at": 0},
    "Add up to 6% above the 10W": {"add": 6.0},
    "Add up to 4% above the 10W": {"add": 4.0},
    "Accumulate down to 4% under the 10W": {"under": 4.0},
    "a stretched stock on Hold again": {"wait_is_hold": True},
    "Momentum Fading on Hold again": {"fading_is_hold": True},
    "a strong stock at weekly RS 5": {"rs_min": 5.0},
    "a strong stock within 20% of the high": {"high": 20.0},
    "a turning S1 on Caution when TA says Exit": {"s1_waits": False},
    "weak price at 30% under the high": {"weak": (-10.0, 30.0)},
    "the Wrap lists ignored": {"wrap_lists": False},
    "a news downgrade forgotten after 14 days": {"rating_memory": 14},
    "Optimistic management at +1 again": {"optimistic": 1},
    "S4 + Maintain/Add on Hold again": {"s4_turn": ("Maintain/Add",)},
}
missed = [name for name, change in PLANTED.items() if not compare(6_000, 7, {**RULES, **change})[0]]
check(not missed, f"R3: each of {len(PLANTED)} bugs planted in the reference is caught ({missed or 'all caught'})")

print("FAILURES:", fails)
sys.exit(fails)
