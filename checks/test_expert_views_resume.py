"""Expert Views: 3 tickers at a time, and a scheduled retry resumes (2026-10-23).

Serial runs had reached 4-6 h a night against GitHub's 360-minute job limit, and
every gate retry of a slot started again from the first ticker -- on 2026-10-20
four attempts re-analysed what earlier ones had finished. Offline: Gemini, the
snapshot and the store are stubbed with invented tickers.
"""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import os, re, threading, time
from datetime import datetime, timezone

import refresh_expert_views as rev

fails = 0
def check(ok, label):
    global fails; fails += not ok; print("PASS" if ok else "FAIL", label)

utc = lambda *a: datetime(*a, tzinfo=timezone.utc)

# --- the slot this run works: latest 21:00 ET (01:00 ET until 2026-11-26), both sides of daylight saving
check(rev.slot_start_utc(utc(2026, 10, 23, 2, 0)) == utc(2026, 10, 23, 1, 0), "22:00 EDT -> tonight's 21:00 EDT slot (01:00 UTC)")
check(rev.slot_start_utc(utc(2026, 10, 23, 0, 30)) == utc(2026, 10, 22, 1, 0), "20:30 EDT -> last night's slot, not one in the future")
check(rev.slot_start_utc(utc(2026, 10, 23, 6, 30)) == utc(2026, 10, 23, 1, 0), "02:30 EDT: a retry still works the 21:00 slot")
check(rev.slot_start_utc(utc(2026, 11, 3, 3, 0)) == utc(2026, 11, 3, 2, 0), "22:00 EST -> 21:00 EST is 02:00 UTC after the clocks change")
wf = (REPO / ".github/workflows/expert-views.yml").read_text()
check(re.search(rf'slots: "{rev.SLOT_HOUR_ET}"', wf) is not None,
      f"SLOT_HOUR_ET ({rev.SLOT_HOUR_ET}) is the expert-views gate's slot")

# --- what counts as already done
since = utc(2026, 10, 23, 5, 0)
good = {"verdict": "HOLD", "headline": "h", "model_used": "m", "as_of": "2026-10-23 06:10"}
check(rev.written_since(good, since), "a valid view written after the slot is done")
check(not rev.written_since({**good, "as_of": "2026-10-23 04:59"}, since), "one written before the slot is not")
check(not rev.written_since({"verdict": "PENDING", "headline": "Analysis pending", "as_of": "2026-10-23 06:10"}, since),
      "a pending placeholder written after the slot is not done")
check(not rev.written_since(None, since) and not rev.written_since({**good, "as_of": "garbage"}, since),
      "no view, or an unreadable as_of, is not done")
# Owner, 2026-12-18: a write-up made because the news search failed is searched for again on a top-up night.
check(not rev.written_since({**good, "news_source": "⚪ No Source"}, since),
      "a write-up made after its news search failed (No Source) is not done")
check(rev.written_since({**good, "news_source": "🔍 Gemma-4-26B (Google Search)"}, since)
      and rev.written_since({**good, "news_source": "🔍 3.6 Flash (Google Search)"}, since),
      "one whose search answered -- news or none, Gemma or a backup -- is done")
check(not rev.news_search_failed(None) and not rev.news_search_failed({"news_source": None}),
      "no view, or no news_source, is not a failed search")

# --- the job itself, stubbed
WL = {"wl_a": [f"A{i}" for i in range(6)], "wl_b": ["A1"] + [f"B{i}" for i in range(4)]}
SNAP = {"per_market": {m: [{"ticker": t, "company_name": t, "trend": "Uptrend", "stage": "S2 Advancing"} for t in tks] for m, tks in WL.items()}}
real_sleep = time.sleep          # rev.time IS the time module: keep the real one for the stub
rev.time.sleep = lambda s: None

def run(env, store):
    for k in ("REFRESH_MARKETS", "REFRESH_LIMIT", "GITHUB_EVENT_NAME", "SCHEDULED_DISPATCH"):
        os.environ.pop(k, None)
    os.environ.update(env)
    calls, live, peak, lock = [], [0], [0], threading.Lock()

    def gen(client, row, **kw):
        with lock:
            live[0] += 1; peak[0] = max(peak[0], live[0])
        real_sleep(0.05)       # real, so overlap is observable
        with lock:
            live[0] -= 1; calls.append(row["ticker"])
        return {"verdict": "HOLD", "headline": "new", "model_used": "m",
                "as_of": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")}

    rev.get_gemini_api_key = lambda: "k"
    rev.llm_util.make_client = lambda key: object()
    rev.load_data_snapshot = lambda: SNAP
    rev.load_watchlists = lambda: WL
    rev.load_expert_views = lambda: store
    rev.save_expert_views = lambda s: None
    rev.load_fundamentals = lambda: {}
    rev.generate_expert_view = gen
    rev.active_alerts_for_prompt = lambda rows: None
    rev.alerts_text_for = lambda a, t: ""
    rev.main()
    return calls, peak[0]

now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")
old = (datetime(2020, 1, 1)).strftime("%Y-%m-%d %H:%M")
def store_with_done():
    s = {t: {"verdict": "HOLD", "headline": "x", "model_used": "m", "as_of": old} for tks in WL.values() for t in tks}
    for t in ("A0", "A1", "B2"):
        s[t] = {**s[t], "as_of": now}          # already analysed this slot
    s["A3"] = {"verdict": "PENDING", "headline": "Analysis pending", "as_of": now}   # a failure stub: not done
    return s

ALL = sorted({t for tks in WL.values() for t in tks})
calls, peak = run({"GITHUB_EVENT_NAME": "schedule"}, store_with_done())
check(sorted(calls) == sorted(set(ALL) - {"A0", "A1", "B2"}),
      f"a scheduled full run skips the tickers done this slot and redoes the failure stub ({sorted(calls)})")
check(peak == rev.MAX_CONCURRENT_TICKERS == 3, f"tickers are analysed 3 at a time (peak {peak})")
check(len(calls) == len(set(calls)), "a ticker in two watchlists is analysed once")

# A write-up done since the cut-off but made without news (the search failed) is redone; one whose search
# answered stays done (owner, 2026-12-18).
_s = store_with_done()
_s["A1"] = {**_s["A1"], "news_source": "⚪ No Source"}
_s["B2"] = {**_s["B2"], "news_source": "🔍 Gemma-4-26B (Google Search)"}
calls, _ = run({"GITHUB_EVENT_NAME": "schedule"}, _s)
check(sorted(calls) == sorted(set(ALL) - {"A0", "B2"}),
      f"a scheduled run redoes a write-up made without news, not one whose search answered ({sorted(calls)})")

calls, _ = run({"GITHUB_EVENT_NAME": "workflow_dispatch"}, store_with_done())
check(sorted(calls) == ALL, "a manual dispatch redoes everything")
# The Cloudflare Worker's dispatch for the slot (owner, 2026-11-02) is the scheduled run, so it resumes.
calls, _ = run({"GITHUB_EVENT_NAME": "workflow_dispatch", "SCHEDULED_DISPATCH": "true"}, store_with_done())
check(sorted(calls) == sorted(set(ALL) - {"A0", "A1", "B2"}),
      f"a Worker dispatch for the slot (scheduled=true) resumes like a schedule ({sorted(calls)})")
calls, _ = run({"GITHUB_EVENT_NAME": "workflow_dispatch", "SCHEDULED_DISPATCH": "false"}, store_with_done())
check(sorted(calls) == ALL, "a dispatch by hand (scheduled=false) still redoes everything")
calls, _ = run({"GITHUB_EVENT_NAME": "workflow_dispatch", "SCHEDULED_DISPATCH": "true", "REFRESH_LIMIT": "2"}, store_with_done())
check(sorted(calls) == ["A0", "A1"], "a Worker dispatch with a limit is still a smoke test, not a resume")
calls, _ = run({"GITHUB_EVENT_NAME": "schedule", "REFRESH_MARKETS": "wl_b"}, store_with_done())
check(sorted(calls) == sorted(WL["wl_b"]), "a scoped run (the app's Re-analyze All) redoes its whole watchlist")
calls, _ = run({"GITHUB_EVENT_NAME": "schedule", "REFRESH_LIMIT": "2"}, store_with_done())
check(sorted(calls) == ["A0", "A1"], f"a limited smoke test takes the first N, done or not ({sorted(calls)})")

print("FAILURES:", fails); sys.exit(fails)
