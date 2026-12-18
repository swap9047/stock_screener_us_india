"""The owner's review fixes of 2026-12-18.

  T1  watchlist_moves.clean_ticker removes whitespace INSIDE a ticker (a pasted cell saved
      one with a line break before ".NS"), and the editor and the upload use it
  B1  get_nse_index_tickers asks NSE once more after a bad answer, and names a bad answer
      (HTTP status, type, size) instead of failing with a bare "'Symbol'" KeyError
  B2  member_list: a fresh list is stored; a failing source falls back to the stored list
      while it is under MEMBER_CACHE_MAX_DAYS old, with a count-only warning; else it raises
  B3  the breadth job end to end: a Nifty leg whose list NSE refuses computes from the
      stored list and ends "ok"; a list too old to use still fails the leg
  E1  Expert Take's no-Stage skip ages a stale write-up out (not a failure), keeps a fresh
      one, and carries a still-active news event
  C1  the nightly jobs' summaries: timeouts the retry never reached are failures, the
      retries printed are the ones that ran, and new stocks left without a view are named
  Q3  the published write-up verdict is write_up_verdict, with verdict_note when the live
      Expert Take differs; a pending placeholder publishes only its headline
  L1  prune_library_rows deletes only library rows no view, fact or relation names, after
      the grace days, never more than half at once, and nothing when the check fails

Offline: invented tickers, every network call, model and database faked.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import llm_util
import market_api
import publish_market as pm
import refresh_expert_views as rev
import refresh_fundamentals as rf
import refresh_market_breadth as rmb
import watchlist_moves
from expert_views import NEWS_RISK_CATEGORIES

fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


def captured(fn, *a, **kw):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        result = fn(*a, **kw)
    return result, out.getvalue()


# --- T1 ------------------------------------------------------------------------------
ct = watchlist_moves.clean_ticker
check(ct("ACME\n.NS") == "ACME.NS" and ct(" zed.ns ") == "ZED.NS" and ct("AC ME\t.BO") == "ACME.BO",
      "T1: whitespace inside a ticker is removed, not only at its ends")
check(ct("ACME\u200b.NS") == "ACME.NS" and ct("\ufeffzed") == "ZED", "T1: zero-width characters too")
check(ct(None) == "" and ct("") == "" and ct(123) == "123", "T1: None, blank and a number are handled")
app_src = (REPO / "app.py").read_text()
check("str(t).strip().upper()" not in app_src and 'str(row["Ticker"]).strip().upper()' not in app_src
      and app_src.count("watchlist_moves.clean_ticker(") >= 2,
      "T1: the watchlist editor and the file upload clean tickers the same way")

# --- B1 ------------------------------------------------------------------------------
CSV = "Company Name,Industry,Symbol,Series,ISIN Code\n" + "".join(f"Co {i},X,ZQ{i},EQ,IN{i}\n" for i in range(50))
HTML = "<html><body>Access Denied</body></html>"


class Resp:
    def __init__(self, text, status=200, ctype="text/csv"):
        self.text, self.status_code, self.content = text, status, text.encode()
        self.headers = {"Content-Type": ctype}


def nse(answers):
    calls, sleeps = [], []
    seq = list(answers)

    def get(url, **kw):
        calls.append(url)
        a = seq.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    return types.SimpleNamespace(get=get), calls, sleeps


saved_req, saved_sleep = rmb.requests, rmb.time.sleep
try:
    rmb.requests, calls, sleeps = nse([Resp(HTML, 403, "text/html"), Resp(CSV)])
    rmb.time.sleep = lambda s: sleeps.append(s)
    got = rmb.get_nse_index_tickers("ind_nifty50list.csv", 50)
    check(len(got) == 50 and got[0] == "ZQ0.NS" and len(calls) == 2 and sleeps == [rmb.NSE_LIST_RETRY_WAIT_S],
          f"B1: an error page, then the list: the second ask gets it ({len(calls)} calls, waits {sleeps})")

    rmb.requests, calls, sleeps = nse([Resp(HTML, 200, "text/html"), Resp(HTML, 403, "text/html")])
    try:
        rmb.get_nse_index_tickers("ind_nifty50list.csv", 50)
        check(False, "B1: two bad answers raise")
    except ValueError as e:
        msg = str(e)
        check("ind_nifty50list.csv" in msg and "HTTP 403" in msg and "text/html" in msg and "bytes" in msg
              and "Symbol" not in msg, f"B1: the error names the answer, not a missing column ({msg})")
    except KeyError as e:
        check(False, f"B1: a bare KeyError escaped ({e!r})")

    rmb.requests, calls, sleeps = nse([ConnectionError("down"), Resp(CSV)])
    check(len(rmb.get_nse_index_tickers("ind_nifty50list.csv", 50)) == 50,
          "B1: a request that raises is asked once more too")
    check(rmb._nse_symbols("Symbol\nZQ1\n\nZQ2 \n") == ["ZQ1.NS", "ZQ2.NS"] and rmb._nse_symbols("") is None
          and rmb._nse_symbols("Name\nx\n") is None, "B1: blank symbols are dropped; no Symbol column is no list")
finally:
    rmb.requests, rmb.time.sleep = saved_req, saved_sleep

# --- B2 ------------------------------------------------------------------------------
FMT = "%Y-%m-%d %H:%M"
NOW = datetime(2026, 12, 18, 8, 0, tzinfo=timezone.utc)
now_s = NOW.strftime(FMT)
ago = lambda d: (NOW - timedelta(days=d)).strftime(FMT)  # noqa: E731
LIST = [f"ZQ{i}.NS" for i in range(40)]


def failing():
    raise ValueError("ind_nifty50list.csv: NSE returned no member list (HTTP 403, text/html, 120 bytes)")


res = {"members": {}}
out = captured(rmb.member_list, "NIFTY50", "Nifty 50", lambda: list(LIST), res, now_s)
check(out[0] == LIST and res["members"]["NIFTY50"] == {"as_of": now_s, "tickers": LIST} and out[1] == "",
      "B2: a fresh list is used and stored with its time")

res = {"members": {"NIFTY50": {"as_of": ago(2), "tickers": LIST}}}
got, text = captured(rmb.member_list, "NIFTY50", "Nifty 50", failing, res, now_s)
check(got == LIST and res["members"]["NIFTY50"]["as_of"] == ago(2),
      "B2: a failing source falls back to the stored list, which keeps its own date")
check(text.startswith("::warning::Nifty 50: member list unavailable") and "40-name" in text
      and not any(t in text for t in LIST), f"B2: ...with a warning that names no symbol ({text.strip()})")

for label, stored in (("older than the limit", {"as_of": ago(rmb.MEMBER_CACHE_MAX_DAYS + 1), "tickers": LIST}),
                      ("nothing stored", None), ("an empty list", {"as_of": ago(1), "tickers": []}),
                      ("an unreadable date", {"as_of": "soon", "tickers": LIST})):
    res = {"members": {"NIFTY50": stored} if stored else {}}
    try:
        captured(rmb.member_list, "NIFTY50", "Nifty 50", failing, res, now_s)
        check(False, f"B2: {label} -> the source's error is raised")
    except ValueError:
        check(True, f"B2: {label} -> the source's error is raised (the leg fails as before)")

# --- B3 ------------------------------------------------------------------------------
seen = {}


def fake_breadth(tickers, label, tz, hhmm):
    seen[label] = list(tickers)
    return {"total": len(tickers), "pct_above": 50.0, "history": {"2026-12-17": 50.0},
            "partial": False, "unpublished": []}


def nse_lists(name, size=None):
    raise ValueError(f"{name}: NSE returned no member list (HTTP 403, text/html, 120 bytes)")


stamp = lambda d: (datetime.now(timezone.utc) - timedelta(days=d)).strftime(FMT)  # noqa: E731
stored_file = {"as_of": stamp(1), "markets": {}, "status": {}, "members": {
    "NIFTY50": {"as_of": stamp(2), "tickers": LIST[:10]},
    "NIFTYSMALL250": {"as_of": stamp(rmb.MEMBER_CACHE_MAX_DAYS + 5), "tickers": LIST}}}
names = ("BREADTH_FILE", "get_sp500_tickers", "get_nasdaq100_tickers", "get_nifty500_tickers",
         "get_nse_index_tickers", "calculate_breadth", "expected_session", "is_live")
saved = {n: getattr(rmb, n) for n in names}
with tempfile.TemporaryDirectory() as d:
    path = os.path.join(d, "market_breadth.json")
    Path(path).write_text(json.dumps(stored_file))
    try:
        rmb.BREADTH_FILE = path
        rmb.get_sp500_tickers = lambda: ["ZQUS1", "ZQUS2"]
        rmb.get_nasdaq100_tickers = lambda: ["ZQUS1"]
        rmb.get_nifty500_tickers = lambda: list(LIST)
        rmb.get_nse_index_tickers = nse_lists
        rmb.calculate_breadth = fake_breadth
        rmb.expected_session = lambda tz, hhmm, **k: "2026-12-17"
        rmb.is_live = lambda day, tz, hhmm, **k: False
        _, text = captured(rmb.main)
        written = json.loads(Path(path).read_text())
    finally:
        for n, v in saved.items():
            setattr(rmb, n, v)
st = written["status"]
check(st.get("NIFTY50") == "ok" and seen.get("Nifty 50") == LIST[:10],
      f"B3: NSE refused Nifty 50's list; the stored one was used and the leg is ok ({st.get('NIFTY50')})")
check(st.get("NIFTYSMALL250") == "failed" and st.get("NIFTYMID150") == "failed",
      "B3: a list past the limit, or none stored, still fails the leg (the verify step turns the run red)")
check(st.get("INDIA") == "ok" and written["members"]["INDIA"]["tickers"] == LIST
      and written["members"]["NIFTY50"]["as_of"] == stamp(2),
      "B3: a list that downloaded is stored for next time; a stood-in one keeps its date")
check(set(written) >= {"as_of", "markets", "status", "members"} and "::warning::Nifty 50" in text
      and not any(t in text for t in LIST), "B3: the file carries the lists; the log names no member")

# --- E1 ------------------------------------------------------------------------------
STAMP = lambda dt: dt.strftime(FMT)  # noqa: E731
now = datetime.now(timezone.utc)
risk = {"material_negative": True, "category": NEWS_RISK_CATEGORIES[0], "quote": "an invented quote",
        "date": (now - timedelta(days=3)).date().isoformat()}
WL = {"wl_a": ["ZQ01", "ZQ02", "ZQ03"]}
ESNAP = {"per_market": {"wl_a": [{"ticker": "ZQ01", "company_name": "ZQ01", "stage": None},
                                 {"ticker": "ZQ02", "company_name": "ZQ02", "stage": None},
                                 {"ticker": "ZQ03", "company_name": "ZQ03", "stage": None}]}}


def view(days, **extra):
    return {"verdict": "ACCUMULATE", "headline": "old write-up", "model_used": "m",
            "as_of": STAMP(now - timedelta(days=days)), "news_source": "search", **extra}


def harness(mod, snapshot, store, gen=None, sentiment=None):
    for k in ("REFRESH_MARKETS", "REFRESH_LIMIT", "SCHEDULED_DISPATCH", "REFRESH_PENDING_ONLY",
              "REFRESH_SENTIMENT_FIRST"):
        os.environ.pop(k, None)
    os.environ["GITHUB_EVENT_NAME"] = "workflow_dispatch"   # a run by hand: everything in scope is planned
    mod.time.sleep = lambda s: None
    mod.get_gemini_api_key = lambda: "k"
    mod.llm_util.make_client = lambda key: object()
    mod.llm_util.log_key_usage = lambda client: None
    mod.load_data_snapshot = lambda: snapshot
    mod.load_watchlists = lambda: {m: [r["ticker"] for r in rows] for m, rows in snapshot["per_market"].items()}
    if mod is rev:
        rev.load_expert_views = lambda: store
        rev.save_expert_views = lambda s: None
        rev.load_fundamentals = lambda: {}
        rev.active_alerts_for_prompt = lambda rows: None
        rev.alerts_text_for = lambda a, t: ""
        rev.generate_expert_view = gen or (lambda client, row, **kw: (_ for _ in ()).throw(AssertionError("no call")))
    else:
        rf.TICKER_PAUSE_SECONDS = rf.RETRY_PAUSE_SECONDS = 0
        rf.load_fundamentals = lambda: store
        rf.save_fundamentals = lambda s: None
        rf.generate_fundamental_view = sentiment
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        try:
            mod.main()
        except SystemExit as e:              # a run the fuse stopped exits 1 after its summary
            print(f"exit {e.code}")
    return out.getvalue()


store = {"ZQ01": view(8, news_risk=dict(risk)), "ZQ02": view(2)}
text = harness(rev, ESNAP, store)
z1 = store["ZQ01"]
check(z1.get("headline", "").startswith("Analysis pending -- no Stage Analysis; previous write-up is 8.")
      and z1.get("model_used") == "Error", "E1: a write-up 8 days old with no Stage becomes the pending placeholder")
check((z1.get("news_risk") or {}).get("quote") == "an invented quote", "E1: ...keeping its still-active news event")
check(store["ZQ02"]["headline"] == "old write-up" and "ZQ03" not in store,
      "E1: a 2-day-old write-up is kept; a stock with none gets none")
check("Final failures: 0." in text and "set to pending" in text,
      f"E1: ageing out is not a failure, and the run says what it did ({[l for l in text.splitlines() if 'ZQ01' in l]})")

# --- C1 ------------------------------------------------------------------------------
check(llm_util.unfinished(20, 12, 2, 5) == (10, 3) and llm_util.unfinished(5, 5, 0, 0) == (0, 0),
      "C1: not started = planned minus first-pass runs; not retried = queued minus retries run")
check(llm_util.still_missing({"A": None, "B": {"ok": 1}, "C": {"bad": 1}}, {"A": None, "B": None, "C": None, "D": {"x": 1}},
                             lambda v: bool(v) and "ok" in v) == 2,
      "C1: still_missing counts stocks that had no view and have no valid one")
check(llm_util.leftover_warning("Job", 5, 0, missing=2) == "::warning::Job: 2 stock(s) that had no view still have none.",
      "C1: ...and the warning says so")

TWELVE = [f"ZQ{i:02d}" for i in range(1, 13)]
SNAP12 = {"per_market": {"wl_a": [{"ticker": t, "company_name": t, "stage": "S2 Advancing"} for t in TWELVE]}}


def always_timeout(client, row, **kw):
    raise TimeoutError("Search timed out. Add to retry queue.")


saved_workers = rev.MAX_CONCURRENT_TICKERS, rf.MAX_CONCURRENT_TICKERS
rev.MAX_CONCURRENT_TICKERS = rf.MAX_CONCURRENT_TICKERS = 1   # one at a time, so the fuse stops at a known place
try:
    estore = {t: view(1) for t in TWELVE}
    text = harness(rev, SNAP12, estore, gen=always_timeout)
    check("Processed 10 analyses (0 of them retries)." in text and "Final failures: 10." in text,
          f"C1: Expert Take: 10 timeouts and a tripped fuse -> 0 retries ran, 10 failures "
          f"({[l for l in text.splitlines() if 'Processed' in l or 'Final' in l]})")
    check("Not retried (the run stopped early): 10" in text and "Not started (the run stopped early): 2" in text,
          "C1: ...and it says what the fuse left undone")

    sstore = {t: {"sentiment": "Neutral", "as_of": STAMP(now - timedelta(days=1))} for t in TWELVE[:10]}
    text = harness(rf, SNAP12, sstore, sentiment=always_timeout)
    check("Processed: 10 (0 of them retries)" in text and "Failed: 10" in text and "Not started (the run stopped early): 2" in text,
          f"C1: Sentiment the same ({[l for l in text.splitlines() if 'Processed' in l or 'Failed' in l]})")
    check("2 stock(s) that had no view still have none" in text,
          "C1: the two stocks with no view, never reached, are named in the warning")
finally:
    rev.MAX_CONCURRENT_TICKERS, rf.MAX_CONCURRENT_TICKERS = saved_workers

# --- Q3 ------------------------------------------------------------------------------
good = {"verdict": "HOLD", "headline": "h", "technical_summary": "t", "catalyst_summary": "c",
        "actionable_take": "a", "as_of": "2026-12-13 02:00", "model_used": "m"}
ai = market_api.ai_views(good, None, "Accumulate")
e = ai["expert"]
check("verdict" not in e and e["write_up_verdict"] == "HOLD" and "Accumulate" in e["verdict_note"]
      and "Hold" in e["verdict_note"] and "2026-12-13 02:00" in e["verdict_note"],
      f"Q3: a write-up whose verdict the live column no longer has is renamed and noted ({e})")
check("verdict_note" not in market_api.ai_views(good, None, "Hold")["expert"]
      and "verdict_note" not in market_api.ai_views(good, None, None)["expert"],
      "Q3: the same verdict, or no live one, carries no note")
stub = {"verdict": "HOLD", "headline": "Analysis pending -- no Stage Analysis", "technical_summary": "Technical data available in table.",
        "as_of": "2026-12-18 02:00", "model_used": "Error"}
check(market_api.ai_views(stub, None, "Pending")["expert"] == {"headline": stub["headline"], "as_of": stub["as_of"]},
      "Q3: a pending placeholder publishes its headline and date only (its HOLD is not a verdict)")
legacy = {"verdict": "ACCUMULATE", "headline": "h", "as_of": "2026-12-10 02:00"}
up = market_api.expert_write_up(legacy, "Caution")
check(up["write_up_verdict"] == "ACCUMULATE" and "verdict" not in up and "Caution" in up["verdict_note"]
      and legacy == {"verdict": "ACCUMULATE", "headline": "h", "as_of": "2026-12-10 02:00"},
      "Q3: a block stored the old way is read too, and not changed in place")
again = market_api.expert_write_up(up, "Accumulate")
check("verdict_note" not in again and again["write_up_verdict"] == "ACCUMULATE",
      "Q3: a refilled write-up's note follows the verdict of the moment (market_lookup.lookup)")
rec = market_api.public_record({"ticker": "ZED.NS", "expert_take": "Caution"}, "screener", good, None)
check(rec["ai"]["expert"]["write_up_verdict"] == "HOLD" and "Caution" in rec["ai"]["expert"]["verdict_note"],
      "Q3: public_record passes the row's live Expert Take")
import stock_data  # noqa: E402
check("write_up_verdict" in next(c["description"] for c in market_api.catalog(dict(stock_data.DEFAULT_SETTINGS))
                                  if c["field"] == market_api.AI_GROUP),
      "Q3: the catalog tells a reader which verdict is current")


# --- L1 ------------------------------------------------------------------------------
class Cur:
    def __init__(self, counts, fail=None):
        self.counts, self.sql, self.params, self.fail, self.rowcount = list(counts), [], [], fail, -1
        self.doomed = counts[-1]     # the second count: what the DELETE removes

    def execute(self, sql, params=None):
        if self.fail and self.fail in sql:
            raise PermissionError("permission denied for table kg_facts")
        self.sql.append(sql)
        self.params.append(params)
        if sql.startswith("DELETE"):
            self.rowcount = self.doomed

    def fetchall(self):
        v = self.counts.pop(0)
        return [v if isinstance(v, tuple) else (v,)]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class Conn:
    def __init__(self, cur):
        self.cur = cur

    def cursor(self):
        return self.cur

    def transaction(self):
        return contextlib.nullcontext()


SEES = (True, True, True)   # the role sees rows of kg_views, kg_facts and kg_relations
c = Cur([SEES, 263, 43])
n, text = captured(pm.prune_library_rows, Conn(c))
delete = [s for s in c.sql if s.startswith("DELETE")]
check(n == 43 and len(delete) == 1 and c.params[-1] == (pm.LIBRARY_ORPHAN_GRACE_DAYS,),
      f"L1: 43 of 263 library rows the library no longer names are deleted ({n})")
w = delete[0] if delete else ""
check("m.source = 'library'" in w and "kg_views" in w and "kg_facts" in w and "kg_relations" in w
      and "from_key" in w and "to_key" in w and "make_interval(days => %s)" in w,
      "L1: ...only library rows, named in no view, fact or relation, past the grace days")
c = Cur([SEES, 263, 0])
check(captured(pm.prune_library_rows, Conn(c))[0] == 0 and not any(s.startswith("DELETE") for s in c.sql),
      "L1: nothing to delete -> no DELETE")
c = Cur([SEES, 100, 60])
n, text = captured(pm.prune_library_rows, Conn(c))
check(n is None and not any(s.startswith("DELETE") for s in c.sql) and "::warning::Library rows not pruned: 60 of 100" in text,
      "L1: more than half the rows at once is a reading problem: nothing deleted, a warning")
c = Cur([SEES, 10, 9])
check(captured(pm.prune_library_rows, Conn(c))[0] == 9, "L1: under the floor of 20 a small library still prunes")
c = Cur([SEES, 263, 43], fail="kg_facts")
n, text = captured(pm.prune_library_rows, Conn(c))
check(n is None and not any(s.startswith("DELETE") for s in c.sql) and "PermissionError" in text and "kg_facts" not in text,
      f"L1: a role that cannot read the key columns deletes nothing, and the log names only the error type ({text.strip()})")
c = Cur([(True, False, True), 263, 43])
n, text = captured(pm.prune_library_rows, Conn(c))
check(n is None and not any(s.startswith("DELETE") for s in c.sql) and not any("kg_market" in s for s in c.sql)
      and "::warning::Library rows not pruned: this role sees no rows" in text,
      "L1: a role that sees no facts (a grant without its read policy) deletes nothing and warns")
src = (REPO / "publish_market.py").read_text()
check("pruned = prune_library_rows(conn) if n else None" in src,
      "L1: the library publish prunes only after a run that priced something")

print("FAILURES:", fails)
sys.exit(fails)
