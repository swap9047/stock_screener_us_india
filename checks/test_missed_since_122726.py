"""Redo only the stocks an AI run missed (owner, 2026-12-27: "redo for failures once round 1 completes").

A full run of Sentiment or Expert Take leaves some stocks with their older view, or writes them without news, when
Google's search fails for them: 21 to 76 stocks on each full run of 2026-12-16 to 12-26, scattered over the whole list. The
nightly top-up redoes what the last full NIGHT missed; a run by hand could redo everything, the first N or a watchlist,
never just those. `missed_since` gives a run by hand the same cut-off: the time the earlier run started.

M1  llm_util.missed_since(): blank is None; "YYYY-MM-DD HH:MM" is read as UTC; anything else, or a time still to come, stops
    the run with an ::error:: -- it must never be read as "everything", hours of model calls
M2  Sentiment: only the stocks with nothing written since then, a search-failed one and a failure stub included, and one
    whose main search failed while the narrower follow-up worked (partial facts) -- which the nightly top-up counts as done
M3  Expert Take: the same, a write-up made without news included; a stock with no Stage is still skipped
M4  it combines with `markets` and `limit`: the first N MISSED stocks, not the missed ones among the first N
M5  a time neither job can read: no model client, no analysis, nothing saved, exit 1
M6  the workflows: a text input (a time, never names), passed to the AI step, titled "partial run" so that the slot gate
    never counts it as the night's work
"""

import contextlib
import io
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import yaml

import llm_util
import refresh_expert_views as rev
import refresh_fundamentals as rf

fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


ENV_KEYS = ("REFRESH_MARKETS", "REFRESH_LIMIT", "REFRESH_PENDING_ONLY", "REFRESH_MISSED_SINCE", "GITHUB_EVENT_NAME",
            "SCHEDULED_DISPATCH", "REFRESH_SENTIMENT_FIRST")


def set_env(env):
    for k in ENV_KEYS:
        os.environ.pop(k, None)
    os.environ.update(env)


def run(fn):
    """(what it returned, the exit code or None, what it printed)."""
    buf, code, out = io.StringIO(), None, None
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        try:
            out = fn()
        except SystemExit as e:
            code = e.code
    return out, code, buf.getvalue()


stamp = lambda dt: dt.strftime("%Y-%m-%d %H:%M")
NOW = datetime.now(timezone.utc).replace(second=0, microsecond=0)
START = NOW - timedelta(hours=3)          # when the earlier run started
MANUAL = {"GITHUB_EVENT_NAME": "workflow_dispatch"}

# --- M1 -----------------------------------------------------------------------------------------------
read = getattr(llm_util, "missed_since", lambda: "no such function")
for value in (None, "", "   "):
    set_env({} if value is None else {"REFRESH_MISSED_SINCE": value})
    out, code, _ = run(read)
    check(out is None and code is None, f"M1: {value!r} means no cut-off")
set_env({"REFRESH_MISSED_SINCE": " 2026-01-15 03:56 "})
out, code, _ = run(read)
check(out == datetime(2026, 1, 15, 3, 56, tzinfo=timezone.utc), f"M1: a time is read as UTC ({out})")
BAD = {repr(v): v for v in ("yesterday", "03:56", "2026-01-15", "15-01-2026 03:56", "2026-13-01 00:00", "2026-01-15 03:56 ET", "0")}
for name, value in {**BAD, "a time still to come": stamp(NOW + timedelta(hours=5))}.items():
    set_env({"REFRESH_MISSED_SINCE": value})
    out, code, text = run(read)
    check(code == 1 and "::error::" in text, f"M1: {name} stops the run")

# --- fixtures for M2 - M5 -----------------------------------------------------------------------------
WL = {"wl_a": ["A0", "A1"], "wl_b": ["B0", "B1"], "wl_c": ["C0", "C1", "C2", "NOSTAGE"]}
SNAP = {"per_market": {m: [{"ticker": t, "company_name": t, "stage": None if t == "NOSTAGE" else "S2 Advancing"} for t in tks]
                       for m, tks in WL.items()}}
GOOD = {"rf": {"sentiment": "Positive", "reasoning": "r", "model_used": "m", "news_source": "g"},
        "rev": {"verdict": "HOLD", "headline": "h", "model_used": "m", "news_source": "g"}}
FAILED = {"rf": {"sentiment": "Unknown", "reasoning": "Analysis pending -- failed", "model_used": "Error"},
          "rev": {"verdict": "PENDING", "headline": "Analysis pending"}}


def store(kind):
    """What the earlier run left: A0 and B0 written by it (B0 in its first minute), A1 a minute before it, B1 with no view,
    C0 written by it without news because the search failed, C1 a failure stub it wrote, C2 written after the main search
    failed and only the narrower follow-up worked."""
    good = GOOD[kind]
    at = lambda dt, view=good: {**view, "as_of": stamp(dt)}
    return {"A0": at(START + timedelta(hours=1)), "A1": at(START - timedelta(minutes=1)), "B0": at(START),
            "C0": {**at(START + timedelta(hours=1)), "news_source": "⚪ No Source"},
            "C1": at(START + timedelta(hours=1), FAILED[kind]),
            "C2": {**at(START + timedelta(hours=1)), "news_source": "⚪ No Source + 🎯 targeted"}}


calls, saves, clients = [], [], []


def wire(kind):
    """Fakes for one job: no key, no network, no files. Every analysis, save and model client is recorded."""
    del calls[:], saves[:], clients[:]
    mod = {"rf": rf, "rev": rev}[kind]
    held = store(kind)
    mod.time.sleep = lambda s: None
    mod.get_gemini_api_key = lambda: "k"
    mod.llm_util.make_client = lambda key: clients.append(key) or object()
    mod.llm_util.log_key_usage = lambda client: None
    mod.load_data_snapshot = lambda: SNAP
    mod.load_watchlists = lambda: WL
    fresh = lambda row: calls.append(row["ticker"]) or {**GOOD[kind], "as_of": stamp(datetime.now(timezone.utc))}
    if kind == "rf":
        rf.load_fundamentals = lambda: held
        rf.save_fundamentals = lambda s: saves.append(1)
        rf.generate_fundamental_view = lambda client, row, is_retry=False: fresh(row)
    else:
        rev.load_expert_views = lambda: held
        rev.save_expert_views = lambda s: saves.append(1)
        rev.load_fundamentals = lambda: {}
        rev.active_alerts_for_prompt = lambda rows: None
        rev.alerts_text_for = lambda a, t: ""
        rev.generate_expert_view = lambda client, row, **kw: fresh(row)
    return mod


def job(kind, **env):
    set_env({**MANUAL, **env})
    mod = wire(kind)
    _, code, text = run(mod.main)
    return sorted(calls), code, text


# --- M2 / M3 ------------------------------------------------------------------------------------------
since = {"REFRESH_MISSED_SINCE": stamp(START)}
for kind, name, tag, missed in (("rf", "Sentiment", "M2", ["A1", "B1", "C0", "C1", "C2", "NOSTAGE"]),
                                ("rev", "Expert Take", "M3", ["A1", "B1", "C0", "C1", "C2"])):
    got, code, text = job(kind, **since)
    check(got == missed and code is None,
          f"{tag}: {name} redoes only what that run missed: older view, none, no news, a failure stub, partial news ({got})")
    check(f"since {stamp(START)} UTC" in text and "2 ticker(s) already done since" in text and f"{len(missed)} to analyse" in text
          and "this slot" not in text and "Top-up" not in text,
          f"{tag}: ...and says so: the cut-off, 2 done, {len(missed)} to analyse, no talk of a slot")
    got, _, _ = job(kind)
    check(got == [t for t in sorted(t for v in WL.values() for t in v) if kind == "rf" or t != "NOSTAGE"],
          f"{tag}: without it a run by hand still redoes every stock ({len(got)})")

check(rf.written_since(store("rf")["C2"], START) and not rf.written_since(store("rf")["C0"], START),
      "M2: the nightly rule is unchanged: partial news counts as written, no news does not")

# --- M4 -----------------------------------------------------------------------------------------------
for kind, name in (("rf", "Sentiment"), ("rev", "Expert Take")):
    got, _, _ = job(kind, REFRESH_MARKETS="2", **since)
    check(got == ["B1"], f"M4: {name}, one watchlist: only its missed stock ({got})")
    got, _, _ = job(kind, REFRESH_LIMIT="2", **since)
    check(got == ["A1", "B1"], f"M4: {name}, a limit of 2: the first two missed stocks ({got})")

# --- M5 -----------------------------------------------------------------------------------------------
for kind, name in (("rf", "Sentiment"), ("rev", "Expert Take")):
    got, code, text = job(kind, REFRESH_MISSED_SINCE="last night")
    check(got == [] and code == 1 and not saves and not clients and "::error::" in text,
          f"M5: {name} with a time it cannot read analyses nothing, saves nothing and fails ({got}, exit {code})")

# --- M6 -----------------------------------------------------------------------------------------------
for wf_name, step_name in (("expert-views.yml", "Generate AI Expert Views"), ("fundamentals.yml", "Generate AI Fundamental Views")):
    wf = yaml.safe_load((REPO / ".github/workflows" / wf_name).read_text())
    inp = wf.get("on", wf.get(True))["workflow_dispatch"]["inputs"].get("missed_since") or {}
    check(inp.get("default") == "" and inp.get("required") is False and "UTC" in inp.get("description", ""),
          f"M6: {wf_name} has a missed_since input, blank by default, described as a UTC time")
    step = next(s for s in wf["jobs"]["build"]["steps"] if s.get("name") == step_name)
    check(step["env"].get("REFRESH_MISSED_SINCE") == "${{ github.event.inputs.missed_since }}",
          f"M6: {wf_name} passes it to the AI step")
    title = wf["run-name"]
    check("github.event.inputs.missed_since" in title.split("&&")[0] and "'partial run'" in title,
          f"M6: {wf_name} titles such a run 'partial run' (never the slot's work)")

set_env({})
print("FAILURES:", fails)
sys.exit(fails)
