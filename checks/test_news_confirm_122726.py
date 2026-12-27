"""A second question before a news item or a broker change counts in Sentiment (owner, 2026-12-27).

The Expert Take search asks for the news of the last 14 days, and the small search model gives an older story a date inside
that window: an order won in August came back dated last week, a plan approved in summer was stored under three dates in
six weeks. Each was worth a point. A broker that only raised its price target was recorded as an upgrade, and a website
author as a broker. Eight of 163 Sentiment labels were wrong that way on 2026-12-27. Asked plainly "when was this first
announced?", the same model gave the right date -- so nothing counts until that second question has confirmed it.

N1  the question never shows the date the first search gave, nor the 14-day window: they are what the date was fitted to
N2  reading the answer: the three lines, whatever the decoration; anything else is a failed try, asked again on another key
N3  what an answer does to a news item: confirmed with its FIRST date (never a later one), wrong, or unclear
N4  Sentiment counts a confirmed item only; the news flag beside Expert Take is FYI and stays whatever the answer: only the
    first date can end it
N5  carried over from the night before: a confirmed item is not replaced by one nobody could confirm, a story found to be
    old does not push a current one out, and a rating cut's real date is what the 90-day memory keeps
N6  brokers: the newest real rating change the coverage names counts, under the firm that made it; a price target, the
    same rating twice, a website, or a change from before the last results does not
N7  every reader of a broker change goes by the same rule: both Sentiment rules, the tag, Expert Take's prompt, the publish
N8  who is asked: only what would count, once; the search model's memory is no answer; no answer leaves the item open
N9  both jobs ask again, at the end of each run, about every item in scope still without an answer, in place (the
    night's kept / new counts and as_of do not move), and stop with the run's own fuse when the search is down
N10 the hover and Claude chat say what was found but not counted, and why: the write-up's text may still tell the story

Offline: invented companies, fake clients.
"""
import contextlib
import copy
import io
import os
import re
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import expert_views as ev
import fundamentals_eval as fe
import llm_util
import market_api
import model_settings as ms
import news_confirm as nc
import refresh_expert_views as rev
import refresh_fundamentals as rf

llm_util.RETRY_BACKOFF_SECONDS = 0
fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


def quiet(fn, *a, **k):
    """(what it returned, what it printed)."""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        out = fn(*a, **k)
    return out, buf.getvalue()


class Resp:
    """A search reply; `searched` False is one with no search in its grounding record."""

    def __init__(self, text, searched=True):
        self.text = text
        gm = type("GM", (), {"web_search_queries": ["q"] if searched else [], "grounding_chunks": []})()
        self.candidates = [type("Cand", (), {"grounding_metadata": gm})()]


class Client:
    """Answers each prompt with answer(prompt); an exception is raised. Records the prompts."""

    def __init__(self, answer):
        self.answer, self.prompts, self.models = answer, [], self

    def generate_content(self, model, contents, config, **extra):
        self.prompts.append(contents)
        out = self.answer(contents)
        if isinstance(out, Exception):
            raise out
        return out if isinstance(out, Resp) else Resp(out)


class Down(Exception):
    code = 503


DAY = date(2026, 12, 27)
UP = {"material_positive": True, "category": "very large order or contract win", "date": "2026-12-20",
      "quote": "Acme wins a ₹900 crore order from Zed Power (2026-12-20)"}
RISK = {"material_negative": True, "category": "plant or operations disruption", "date": "2026-12-22",
        "quote": "2026-12-22: Fire halts Acme's main plant"}
OK_NEWS = "DATE: 2026-12-19\nFAIR: YES\nSOURCE: exchange filing"

# --- N1 ---------------------------------------------------------------------------------------------------------------
for quote, want in (
        ("Won a ₹900 crore order (2026-12-20)", "Won a ₹900 crore order"),
        ("2026-12-22: Fire halts the main plant", "Fire halts the main plant"),
        ("Buys Zed for $157.6 million (M&A), 2026-12-18", "Buys Zed for $157.6 million (M&A)"),
        ("Approved on December 21, 2026 by the regulator", "Approved by the regulator"),
        ("Downgraded to Hold on Nov 02, 2026; PT $145", "Downgraded to Hold; PT $145"),
        ("Upgraded by Zed (Nov 4) and Qux (Oct. 29)", "Upgraded by Zed and Qux"),
        ("Signed on 21 December 2026", "Signed"),
        ("Upgraded by Zed to Buy in November 2026.", "Upgraded by Zed to Buy.")):
    got = nc.without_dates(quote)
    check(got == want, f"N1: the claim without its dates: {got!r}")
for quote in ("Orders for the X12 CPU secured through calendar 2027", "Adds 3,250 tons and a 2nm line for $22.6B in FY27",
              "ISO 19443.2018 certificate; drug SC451 may 3 to 1"):
    check(nc.without_dates(quote) == quote, f"N1: amounts, products, plan years stay: {quote!r}")
ROW = {"ticker": "ACME.NS", "company_name": "Acme Ltd", "market": "wl1"}
q = nc.news_question(ROW, UP)
check("Acme Ltd (ACME)" in q and "NSE/BSE-listed" in q and "₹900 crore order from Zed Power" in q and UP["category"] in q,
      "N1: the question names the company, its listing, the claim and what it is supposed to be")
check(not re.search(r"\b20\d\d-\d\d-\d\d\b", q) and "14" not in q and "two weeks" not in q.lower() and "recent" not in q.lower(),
      "N1: ...and neither the date it was given nor any window")
check("FIRST" in q and "UNKNOWN" in q, "N1: ...it asks for the first report, and lets the model say it does not know")
BVIEW = {"analyst_action": "upgrade", "analyst_firm": "Zed Securities", "search_window_days": 60,
         "analyst_coverage": "Upgraded by Zed Securities to Buy (Nov 4) and Qux Bank (Oct 29); Third maintains Buy."}
q = nc.broker_question(ROW, BVIEW)
check("Zed Securities" in q and "Qux Bank" in q and "Acme Ltd (ACME)" in q and not re.search(r"Nov 4|Oct 29", q)
      and "price target" in q and "WEBSITE" in q,
      "N1: the broker question carries the whole coverage line without its dates, and says what is not a rating change")

# --- N2 ---------------------------------------------------------------------------------------------------------------
for text, want in (
        (OK_NEWS, (date(2026, 12, 19), True, "exchange filing")),
        ("**DATE:** 2026-08-07\n**FAIR:** no\n**SOURCE:** example.com", (date(2026, 8, 7), False, "example.com")),
        ("Here is what I found.\nDATE: `UNKNOWN`\nFAIR: Unknown\nSOURCE: none", (None, None, "none")),
        ("DATE: 2026-12-19\nFAIR: YES", (date(2026, 12, 19), True, ""))):
    try:
        got = nc.read_news_answer(text)
    except ValueError as e:
        got = e
    check(got == want, f"N2: {text.splitlines()[0]!r} reads as {got}")
for text in ("", "The order was announced on 19 December.", "DATE: December 2026\nFAIR: YES", "DATE: 2026-12-19", "DATE: 2026-13-45\nFAIR: YES"):
    try:
        nc.read_news_answer(text)
        got = "accepted"
    except ValueError:
        got = "refused"
    check(got == "refused", f"N2: not an answer, so a failed try: {text!r}")
ROWS = ("| FIRM | CHANGE | OLD RATING | NEW RATING | DATE | KIND |\n|---|---|---|---|---|---|\n"
        "| Zed Securities | UPGRADE | Hold | Buy | 2026-11-04 | BROKER |\n**Qux Bank** | none | Buy | Buy | UNKNOWN | broker")
got = nc.read_broker_answer(ROWS)
check([(r["firm"], r["change"], r["day"], r["kind"]) for r in got]
      == [("Zed Securities", "UPGRADE", date(2026, 11, 4), "BROKER"), ("Qux Bank", "NONE", None, "BROKER")],
      f"N2: a broker table reads row by row, header and rule lines skipped ({got})")
for text in ("", "Zed Securities upgraded the stock.", "Zed | UPGRADE | Hold | Buy | 2026-11-04", "Zed | UPGRADE | Hold | Buy | 2026-11-04 | Zed"):
    try:
        nc.read_broker_answer(text)
        got = "accepted"
    except ValueError:
        got = "refused"
    check(got == "refused", f"N2: not a broker answer, so a failed try: {text!r}")

# --- N3 ---------------------------------------------------------------------------------------------------------------
s = nc.settle_event(UP, (date(2026, 12, 19), True, "filing"), DAY)
check(s["check"] == "confirmed" and s["date"] == "2026-12-19" and s["said_date"] == "2026-12-20" and s["check_source"] == "filing"
      and s["quote"] == UP["quote"] and "check" not in UP, f"N3: confirmed under its first date, the given one kept beside it ({s})")
s = nc.settle_event(UP, (date(2026, 12, 20), True, ""), DAY)
check(s["check"] == "confirmed" and s["date"] == "2026-12-20" and "said_date" not in s, "N3: the same date: nothing to note")
s = nc.settle_event(UP, (date(2026, 12, 24), True, "a later article"), DAY)
check(s["check"] == "confirmed" and s["date"] == "2026-12-20", "N3: a LATER date is somebody repeating the story: the item never lives longer for it")
s = nc.settle_event(UP, (date(2026, 8, 7), True, "filing"), DAY)
check(s["check"] == "confirmed" and s["date"] == "2026-08-07" and not ev.news_upside_active(s, DAY),
      "N3: an old story gets its real date, and the 14-day rule ends it")
check(nc.settle_event(RISK, (date(2026, 12, 22), False, ""), DAY)["check"] == "wrong", "N3: not what it was called: wrong")
for ans, why in (((None, True, ""), "no date found"), ((date(2026, 12, 20), None, ""), "cannot tell what happened"),
                 ((date(2027, 1, 5), True, ""), "a date still to come")):
    s = nc.settle_event(UP, ans, DAY)
    check(s["check"] == "unclear" and s["date"] == UP["date"], f"N3: {why}: unclear, the item as it was")

# --- N4 ---------------------------------------------------------------------------------------------------------------
row = {"curr_result": "Strong", "curr_mgmt": "Optimistic"}
pts = lambda **news: fe.sentiment_for_row(row, {}, news, DAY)["points"]
yes, no, dunno = ({"check": c} for c in ("confirmed", "wrong", "unclear"))
check([pts(news_upside={**UP, **c}) for c in (yes, no, dunno, {})] == [2, 1, 1, 1],
      "N4: a big order counts once confirmed; wrong, unclear and not yet asked count nothing")
check([pts(news_risk={**RISK, **c}) for c in (yes, no, dunno, {})] == [0, 1, 1, 1], "N4: the same for a plant shutdown")
check([ev.news_risk_active({**RISK, **c}, DAY) for c in (yes, no, dunno, {})] == [True] * 4,
      "N4: the flag beside Expert Take is FYI: it stays even for a wrong one, whose news is real as often as not")
check(not ev.news_risk_active(nc.settle_event(RISK, (date(2026, 8, 27), True, "s"), DAY), DAY), "N4: ...and goes with an old story")
CUT = {"material_negative": True, "category": ev.RATING_DOWNGRADE_CATEGORY, "date": "2026-12-20", "quote": "Agency cuts Acme"}
check(ev.rating_downgrade_known({"news_risk": {**CUT, **no}}, DAY) is None and ev.rating_downgrade_known({"news_risk": CUT}, DAY) == CUT,
      "N4: a rating cut that was none does not cancel an upgrade scan either")

# --- N5 ---------------------------------------------------------------------------------------------------------------
last = {**UP, "quote": "Acme wins the first order", "date": "2026-12-18", **yes}
carry = lambda new, old, key="news_upside": ev.carry_news_risk({key: new}, {key: old, "as_of": "x"}, DAY)[key]
for new, name in (({**UP, **dunno}, "unclear"), (UP, "unanswered"), ({**UP, **no}, "wrong"), (None, "none tonight"),
                  ({**UP, **yes, "date": "2026-08-07"}, "an old story")):
    check(carry(new, last)["quote"] == last["quote"] and carry(new, last)["carried_from"] == "x",
          f"N5: last night's confirmed order stays when tonight's is {name}")
check(carry({**UP, **yes}, last)["quote"] == UP["quote"], "N5: a confirmed new one replaces it")
kept = carry(None, {**RISK, **no}, "news_risk")
check(kept["quote"] == RISK["quote"] and kept["check"] == "wrong" and not nc.open_events({"news_risk": kept}, DAY),
      "N5: a wrong one is carried over too, for the flag: still not counted, not asked about again")
check(carry(UP, {**last, "check": "unclear"})["quote"] == UP["quote"] and carry(UP, {**last, **no})["quote"] == UP["quote"],
      "N5: ...and so does an unanswered one when last night's was not confirmed either")
kept = ev.carry_news_risk({"news_risk": {**CUT, **yes, "date": "2026-11-10"}}, {"news_risk": {**RISK, **yes}, "as_of": "x"}, DAY)
check(kept["news_risk"]["category"] == RISK["category"] and kept["rating_downgrade"]["date"] == "2026-11-10",
      f"N5: a cut found to be 47 days old is remembered under that date though last night's risk is carried over it ({kept})")

# --- N6 ---------------------------------------------------------------------------------------------------------------
ZED = "Zed Securities | UPGRADE | Hold | Buy | 2026-11-04 | BROKER"
QUX = "Qux Bank | DOWNGRADE | Buy | Hold | 2026-12-14 | BROKER"


def settled(answer, view=BVIEW, today=DAY):
    v = copy.deepcopy(view)
    nc.settle_analyst(v, nc.read_broker_answer(answer), today)
    return v["analyst_action"], v["analyst_firm"], v.get("analyst_date"), v["analyst_check"]


check(settled(ZED) == ("upgrade", "Zed Securities", "2026-11-04", "confirmed"), "N6: a real change is confirmed, with its date")
check(settled(f"{ZED}\n{QUX}") == ("downgrade", "Qux Bank", "2026-12-14", "confirmed"),
      "N6: of two real changes the newest counts, whichever the first search had picked")
check(settled(f"Site Author | DOWNGRADE | Buy | Sell | 2026-12-20 | WEBSITE\n{ZED}")[:2] == ("upgrade", "Zed Securities"),
      "N6: a website's or an author's rating is passed over for the broker's")
for name, answer in {
        "only a price target": "Zed Securities | NONE | Buy | Buy | 2026-11-10 | BROKER",
        "the same rating under the word upgrade": "Zed Securities | UPGRADE | Outperform | outperform | 2026-11-10 | BROKER",
        "a website": "Zed Research | UPGRADE | Hold | Buy | 2026-12-14 | WEBSITE",
        "a rating site called a broker": "Zacks Research | UPGRADE | Hold | Buy | 2026-12-14 | BROKER",
        "a kind nobody could tell": "Zed Research | UPGRADE | Hold | Buy | 2026-12-14 | UNKNOWN",
        "no date": "Zed Securities | UPGRADE | Hold | Buy | UNKNOWN | BROKER",
        "a date still to come": "Zed Securities | UPGRADE | Hold | Buy | 2027-01-14 | BROKER",
        "from before the search window": "Zed Securities | UPGRADE | Hold | Buy | 2026-10-01 | BROKER"}.items():
    check(settled(answer) == (None, None, None, "wrong"), f"N6: {name}: no broker change ({settled(answer)})")
check(settled("Zed Securities | UPGRADE | Hold | Buy | 2026-10-28 | BROKER")[0] == "upgrade", "N6: the window's first day is still in it")

# --- N7 ---------------------------------------------------------------------------------------------------------------
FACTS = {"eps_value": None, "guidance_change": None, "analyst_coverage": "x", "earnings_summary": "y", "sentiment": "Neutral",
         "as_of": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"), "analyst_action": "downgrade", "analyst_firm": "Zed Securities"}
sure = {**FACTS, "analyst_check": "confirmed"}
check(fe.score_sentiment(FACTS)[0] == "Neutral" and fe.score_sentiment(sure) == ("Negative", ["Downgrade by Zed Securities"]),
      "N7: the AI rule counts a broker change only once confirmed")
check([fe.sentiment_for_row(row, v, None, DAY)["points"] for v in (FACTS, sure)] == [1, 0], "N7: ...and so does the export rule")
check(fe.evidence_tag(FACTS) == "" and fe.evidence_tag(sure) == "Downgrade", "N7: ...the tag beside the label")
check("Zed Securities" not in ev._quarter_fundamentals_text(FACTS) and "Zed Securities" in ev._quarter_fundamentals_text(sure),
      "N7: ...the facts Expert Take's write-up is given")
pub = [market_api.ai_views(None, v)["sentiment"] for v in (FACTS, sure)]
check("analyst_action" not in pub[0] and "analyst_firm" not in pub[0] and pub[1]["analyst_firm"] == "Zed Securities",
      "N7: ...and what is published to Claude chat")
check("analyst_check" not in fe._normalize_analyst({**sure}), "N7: a model cannot confirm its own reading")

# --- N8 ---------------------------------------------------------------------------------------------------------------
today = datetime.now(timezone.utc).date()
fresh = lambda e, back=3: {**e, "date": (today - timedelta(days=back)).isoformat()}
view = {"news_upside": fresh(UP), "news_risk": fresh(RISK)}
c = Client(lambda p: f"DATE: {today - timedelta(days=4)}\nFAIR: {'YES' if 'order' in p.split('CLAIM')[1][:80] else 'NO'}\nSOURCE: s")
done, text = quiet(nc.check_events, c, view, ROW)
check(done is True and len(c.prompts) == 2 and view["news_upside"]["check"] == "confirmed" and view["news_risk"]["check"] == "wrong"
      and view["news_upside"]["date"] == (today - timedelta(days=4)).isoformat(), "N8: each item that would count is asked about once")
done, _ = quiet(nc.check_events, c, view, ROW)
check(done is True and len(c.prompts) == 2, "N8: ...and never again once answered")
check(UP["quote"] not in text and "crore" not in text and "ACME.NS" in text, "N8: the public log gets the ticker (masked there) and the outcome, not the story")
for e, why in ((fresh(UP, 20), "too old to count"), ({**fresh(UP), "quote": None}, "no quote"), ({**fresh(UP), "material_positive": False}, "not material")):
    c = Client(lambda p: OK_NEWS)
    quiet(nc.check_events, c, {"news_upside": e}, ROW)
    check(not c.prompts, f"N8: nothing is asked about an item that cannot count anyway: {why}")
for cat in ev.NEWS_RISK_CATEGORIES:
    c = Client(lambda p: OK_NEWS)
    quiet(nc.check_events, c, {"news_risk": {**fresh(RISK), "category": cat}}, ROW)
    check(bool(c.prompts) == (cat in fe.SENTIMENT_NEWS_RISK_CATEGORIES), f"N8: a '{cat}' risk is {'asked about' if c.prompts else 'FYI only, not asked about'}")
view = {"news_upside": fresh(UP)}
c = Client(lambda p: Down("503 UNAVAILABLE"))
done, _ = quiet(nc.check_events, c, view, ROW)
check(done is False and view["news_upside"] == fresh(UP) and len(c.prompts) >= 3, f"N8: no answer after every try: the item stays as it was, still open ({len(c.prompts)} tries)")
c = Client(lambda p: Resp(OK_NEWS, searched=False))
done, _ = quiet(nc.check_events, c, view, ROW)
check(done is False and "check" not in view["news_upside"], "N8: an answer given without searching is the model's memory: no answer")
bv = {**copy.deepcopy(BVIEW), "model_sentiment": "Positive", "sentiment": "Neutral", "sentiment_drivers": []}
c = Client(lambda p: f"Zed Securities | UPGRADE | Hold | Buy | {today - timedelta(days=9)} | BROKER")
done, _ = quiet(nc.check_analyst, c, bv, ROW)
check(done is True and bv["analyst_check"] == "confirmed" and bv["sentiment"] == "Positive" and bv["sentiment_drivers"] == ["Upgrade by Zed Securities"],
      f"N8: a confirmed broker change is scored into the stored AI label ({bv['sentiment']}, {bv['sentiment_drivers']})")
bv = {**copy.deepcopy(BVIEW), "model_sentiment": "Positive", "sentiment": "Positive", "sentiment_drivers": ["Upgrade by Zed Securities"]}
c = Client(lambda p: "Zed Securities | NONE | Buy | Buy | UNKNOWN | BROKER")
quiet(nc.check_analyst, c, bv, ROW)
check(bv["analyst_action"] is None and bv["sentiment"] == "Neutral" and bv["sentiment_drivers"] == [], "N8: ...a refuted one is scored out of it")
c = Client(lambda p: ZED)
for v in ({**BVIEW, "analyst_action": None}, {**BVIEW, "analyst_check": "confirmed"}, {**BVIEW, "analyst_firm": "TipRanks"}):
    quiet(nc.check_analyst, c, copy.deepcopy(v), ROW)
check(not c.prompts, "N8: no broker change, a confirmed one or a rating site: nothing to ask")
# Both generators ask as they write.
ROW_S = {**ROW, "stage": "S2 Advancing", "ta_rules": "Maintain/Add"}
write_up = {"verdict": "HOLD", "headline": "h", "technical_summary": "t", "catalyst_summary": "c", "actionable_take": "a",
            "news_upside": {k: v for k, v in fresh(UP).items()}, "news_risk": {"material_negative": False}}
import json


def both(prompt):
    if "CLAIM" in prompt:
        return f"DATE: {today - timedelta(days=200)}\nFAIR: YES\nSOURCE: s"
    return json.dumps(write_up)


out, _ = quiet(ev.generate_expert_view, Client(both), ROW_S, news_text="- Acme wins an order", news_source="g", fundamental_view={})
check(out["verdict"] and out["news_upside"].get("check") == "confirmed" and not ev.news_upside_active(out["news_upside"]),
      f"N8: Expert Take's own write-up comes back with its order dated 200 days ago ({out['news_upside']})")
facts = {"earnings_summary": "PAT up", "future_guidance": "N/A", "analyst_coverage": "Upgraded by Zed Securities", "earnings_report_date": None,
         "eps_value": "5", "guidance_change": None, "analyst_action": "upgrade", "analyst_firm": "Zed Securities", "sentiment": "Positive", "reasoning": "r"}
fe._fetch_last_reported_earnings_date = lambda t, timeout=15: None
fe._yahoo_results_yoy = lambda row, day: {}
asks = []
c = Client(lambda p: asks.append(1) or f"Zed Securities | UPGRADE | Hold | Buy | {today - timedelta(days=9)} | BROKER" if "FIRM | CHANGE" in p else json.dumps(facts))
out, _ = quiet(fe.generate_fundamental_view, c, ROW, news_text="- Upgraded by Zed", news_source="g")
check(len(asks) == 1 and out["analyst_check"] == "confirmed" and out["sentiment"] == "Positive",
      f"N8: Sentiment's view asks once, after its last pass, and is scored with the answer ({len(asks)}, {out['sentiment']})")

# --- N9 ---------------------------------------------------------------------------------------------------------------
stamp = lambda dt: dt.strftime("%Y-%m-%d %H:%M")
NOW = datetime.now(timezone.utc)
WL = {"wl_a": ["A0", "A1", "A2"], "wl_b": ["B0"]}
SNAP = {"per_market": {m: [{"ticker": t, "company_name": f"{t} Corp", "market": m, "stage": "S2 Advancing"} for t in tks] for m, tks in WL.items()}}
ENV = ("REFRESH_MARKETS", "REFRESH_LIMIT", "REFRESH_PENDING_ONLY", "REFRESH_MISSED_SINCE", "GITHUB_EVENT_NAME", "SCHEDULED_DISPATCH", "REFRESH_SENTIMENT_FIRST")


def job(kind, answer, env=None, wl=None):
    """Run one job's main() with nothing to analyse, so only the closing pass works. (store, prompts, saves, log, exit code)"""
    for k in ENV:
        os.environ.pop(k, None)
    os.environ.update({"GITHUB_EVENT_NAME": "workflow_dispatch", "REFRESH_MISSED_SINCE": stamp(NOW - timedelta(hours=3)), **(env or {})})
    lists = wl or WL
    done_at = {"as_of": stamp(NOW - timedelta(hours=1)), "model_used": "m", "news_source": "g"}
    if kind == "rev":
        item = lambda **k: {"verdict": "HOLD", "headline": "h", **done_at, **k}
        store = {t: item(news_upside=fresh(UP)) for tks in lists.values() for t in tks}
        if "A1" in store:
            store["A1"] = item(news_upside={**fresh(UP), "check": "unclear"})
            store["A2"] = item(news_upside=None)
    else:
        item = lambda **k: {"sentiment": "Neutral", "reasoning": "r", **done_at, **k}
        store = {t: item(**copy.deepcopy(BVIEW)) for tks in lists.values() for t in tks}
        if "A1" in store:
            store["A1"] = item(**{**BVIEW, "analyst_check": "confirmed"})
            store["A2"] = item(analyst_action=None)
    client, saves = Client(answer), []
    mod = rev if kind == "rev" else rf
    mod.time.sleep = lambda s: None
    mod.get_gemini_api_key = lambda: "k"
    mod.llm_util.make_client = lambda key: client
    mod.llm_util.log_key_usage = lambda c: None
    mod.load_data_snapshot = lambda: {"per_market": {m: [{"ticker": t, "company_name": f"{t} Corp", "market": m, "stage": "S2 Advancing"} for t in tks]
                                                     for m, tks in lists.items()}}
    mod.load_watchlists = lambda: lists
    if kind == "rev":
        rev.load_expert_views, rev.save_expert_views = (lambda: store), (lambda s: saves.append(1))
        rev.load_fundamentals = lambda: {}
        rev.active_alerts_for_prompt, rev.alerts_text_for = (lambda rows: None), (lambda a, t: "")
    else:
        rf.load_fundamentals, rf.save_fundamentals = (lambda: store), (lambda s: saves.append(1))
    before, code, buf = {t: (id(v), v["as_of"]) for t, v in store.items()}, None, io.StringIO()
    with contextlib.redirect_stdout(buf):
        try:
            mod.main()
        except SystemExit as e:
            code = e.code
    same = all(id(store[t]) == i and store[t]["as_of"] == a for t, (i, a) in before.items())
    return store, client.prompts, saves, buf.getvalue(), code, same


TRIES = len(ms.tiers("E1", {}))         # one question's own tries, in the search chain the jobs use here
NEWS_YES = lambda p: f"DATE: {today - timedelta(days=5)}\nFAIR: YES\nSOURCE: s"
BROKER_YES = lambda p: f"Zed Securities | UPGRADE | Hold | Buy | {today - timedelta(days=9)} | BROKER"
for kind, name, answer, field in (("rev", "Expert Take", NEWS_YES, lambda v: (v.get("news_upside") or {}).get("check")),
                                  ("rf", "Sentiment", BROKER_YES, lambda v: v.get("analyst_check"))):
    store, asked, saves, log, code, same = job(kind, answer)
    check(len(asked) == 2 and set(re.findall(r"(\w\d) Corp", " ".join(asked))) == {"A0", "B0"} and field(store["A0"]) == field(store["B0"]) == "confirmed",
          f"N9: {name} asks about the two open items, not the answered one ({len(asked)} asked)")
    check(same and saves and code is None and "0 to analyse" in log, f"N9: ...in place: no view replaced, no as_of moved, saved, green (exit {code})")
    store, asked, _, _, _, _ = job(kind, answer, {"REFRESH_MARKETS": "2"})
    check(len(asked) == 1 and field(store["B0"]) == "confirmed" and not field(store["A0"]), f"N9: {name} for one watchlist asks about its stocks only")
    many = {"wl_a": [f"C{i:02d}" for i in range(30)]}
    store, asked, _, log, code, _ = job(kind, lambda p: Down("503 UNAVAILABLE"), wl=many)
    check(code == 1 and "::error::Stopped early" in log and len(set(asked)) < 20 and not any(field(v) for v in store.values()),
          f"N9: {name}, the search down: the pass stops after a run of failures, red so the slot's retry asks again ({len(set(asked))} of 30 tried)")
    flaky = lambda p: Down("503 UNAVAILABLE") if "C03" in p else answer(p)
    store, asked, _, log, code, _ = job(kind, flaky, wl={"wl_a": [f"C{i:02d}" for i in range(6)]})
    check(code is None and "1 news item" in log.split("::warning::")[-1] and "C03" not in log.split("::warning::")[-1],
          f"N9: {name}, one without an answer: green, with the count in the closing warning, no name")
    of_one = lambda prompts: sum("C03" in p for p in prompts)
    check(of_one(asked) == 3 * TRIES and len(asked) == 5 + 3 * TRIES, f"N9: ...after three passes, each over what is still open ({of_one(asked)} tries, {len(asked)} asked)")
    busy = [Down("503 UNAVAILABLE")] * TRIES
    store, asked, _, log, code, _ = job(kind, lambda p: busy.pop() if "C03" in p and busy else answer(p), wl={"wl_a": [f"C{i:02d}" for i in range(6)]})
    check(code is None and all(field(v) == "confirmed" for v in store.values()) and "::warning::" not in log and of_one(asked) == TRIES + 1,
          f"N9: {name}, Google too busy in the first pass: answered in the second, nothing left to warn about ({of_one(asked)} tries)")

# --- N10 --------------------------------------------------------------------------------------------------------------
left_out = lambda v, news, r=row: fe.sentiment_for_row(r, v, news, DAY)["not_counted"]
got = left_out(FACTS, {"news_upside": {**UP, **dunno}, "news_risk": RISK})
check(got == ["very large order or contract win, 2026-12-20 (not confirmed)", "plant or operations disruption, 2026-12-22 (not confirmed)",
              "downgrade by Zed Securities (not confirmed)"], f"N10: unclear or not answered yet ({got})")
got = left_out({}, {"news_upside": nc.settle_event(UP, (date(2026, 8, 27), True, ""), DAY), "news_risk": {**RISK, **no}})
check(got == ["very large order or contract win, 2026-12-20 (first announced 2026-08-27)",
              "plant or operations disruption, 2026-12-22 (not what the report says)"], f"N10: an old story and a wrong one ({got})")
v = {**copy.deepcopy(FACTS), "search_window_days": 60}
nc.settle_analyst(v, nc.read_broker_answer("Zed Securities | NONE | Buy | Buy | UNKNOWN | BROKER"), DAY)
check(left_out(v, {}) == ["downgrade by Zed Securities (no broker's rating change found)"], f"N10: a broker that changed nothing ({left_out(v, {})})")
check(left_out(v, {}, {}) == ["downgrade by Zed Securities (no broker's rating change found)"], "N10: ...on the AI rule too")
nc.settle_analyst(v, nc.read_broker_answer(QUX), DAY)
check(left_out(v, {}) == [] and left_out(sure, {"news_upside": {**UP, **yes}}) == [], "N10: nothing to say when all that was found counts")
check(left_out({}, {"news_upside": {**nc.settle_event(UP, (date(2026, 8, 27), True, ""), DAY), "said_date": "2026-12-01"}, "news_risk": None}) == [],
      "N10: ...or when the date it was given has left the 14 days as well")
old = {**FACTS, "as_of": "2026-01-01 00:00"}
check(left_out(old, {}) == [] and left_out(old, {}, {}) == [], "N10: ...or from a view the guard set aside, on either rule")
src = (REPO / "app.py").read_text()
check(src.count("Found but not counted: ") == 2, "N10: the hover and the AI notes show it")
import publish_market
import stock_data as sd
snap = {"generated_at": "2026-12-27T05:00:00+00:00", "per_market": {"wl1": [{"ticker": "ACME.NS", "company_name": "Acme", "last_close": 10.0}]}}
rec = publish_market.screener_records(snap, {"ACME.NS": {"news_upside": {**fresh(UP), **dunno}}}, {"ACME.NS": FACTS}, dict(sd.DEFAULT_SETTINGS),
                                      stage={"meta": {}, "tickers": {"ACME.NS": {"curr_result": "Strong", "uploaded": "2026-12-26"}}})[0]
check(rec["ai"]["sentiment"].get("sentiment_not_counted") == [f"very large order or contract win, {fresh(UP)['date']} (not confirmed)",
                                                              "downgrade by Zed Securities (not confirmed)"],
      f"N10: ...and Claude chat gets it with the label ({rec['ai']['sentiment'].get('sentiment_not_counted')})")
import market_api
said = next(e["description"] for e in market_api.catalog(dict(sd.DEFAULT_SETTINGS)) if e["field"] == market_api.AI_GROUP)
check("sentiment_not_counted" in said and "first announced" in said,
      "N10: ...and is told why the write-up's text can still tell such a story as new")

print("FAILURES:", fails)
sys.exit(fails)
