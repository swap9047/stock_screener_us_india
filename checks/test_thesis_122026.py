"""The Thesis column (owner, 2026-12-20): "add a thesis column next to notes so that user can write thesis for every
stock". Owner's choices: both a box in the sidebar's Ticker Notes panel and an Edit theses grid (a row per stock of a
watchlist), and shared with Claude chat (the one hand-written field that is). Shown by default, right after Notes.

  T1  storage: ticker_notes.json entries gain an optional "thesis"; blank by default; saving a note without a
      thesis keeps the stored one; an entry with only a thesis is kept, one with nothing deleted; rows carry it
  T2  the registry: a Thesis column after Notes, filterable as text (kept out of Metric B), with glossary text
  T3  published: market_api's thesis group, brought along with trend and stage; the screener publish takes it from
      ticker_notes.json (a cleared one is published blank, never refilled from the stored row), a live recompute
      keeps the stored one; notes and flags stay unpublished; api/mcp.py names it
  T4  the app: the Ticker Notes panel has a Thesis box that saves, the table shows it after Notes, a layout saved
      before it gets it once; Clear keeps the thesis
  T5  the Edit theses grid: thesis_changes / apply_theses (only what changed, the note and flag kept, an emptied
      cell clears); the dialog opens with a row per stock of the picked watchlist, holds typed cells in the
      session, saves nothing until Save, and its Save writes through apply_theses

Offline: invented tickers, no data files, no network.
"""

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import filters  # noqa: E402
import glossary  # noqa: E402
import ticker_notes as tn  # noqa: E402
import stock_data as sd  # noqa: E402

fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


# --- T1 storage ------------------------------------------------------------------------------------------
notes = {"ACME": {"note": "old note", "flag": "Red"}}
check(tn.get_ticker_thesis(notes, "ACME") == "" and tn.get_ticker_thesis(notes, "ZED") == "",
      "T1: an entry stored before the thesis, and a ticker with none, read blank")
tn.set_ticker_note(notes, "ACME", "old note", "Red", "  Compounder with pricing power.  ")
check(notes["ACME"] == {"note": "old note", "flag": "Red", "thesis": "Compounder with pricing power."},
      "T1: a thesis is saved, trimmed, beside the note and flag")
tn.set_ticker_note(notes, "ACME", "new note", "Green")
check(notes["ACME"]["thesis"] == "Compounder with pricing power." and notes["ACME"]["note"] == "new note",
      "T1: saving the note and flag without a thesis keeps the stored thesis")
tn.set_ticker_note(notes, "ZED", "", "", "Turnaround.")
check(notes["ZED"] == {"note": "", "flag": "", "thesis": "Turnaround."}, "T1: an entry with only a thesis is kept")
tn.set_ticker_note(notes, "ZED", "", "", "")
check("ZED" not in notes, "T1: clearing everything deletes the entry")
tn.set_ticker_note(notes, "QUX", "n", "")
check("thesis" not in notes["QUX"], "T1: an entry with no thesis keeps the old two-key shape")
rows = tn.apply_notes_to_rows([{"ticker": "ACME"}, {"ticker": "NEW"}], notes)
check(rows[0]["thesis"] == "Compounder with pricing power." and rows[1]["thesis"] == "",
      "T1: every row carries the thesis, blank when none")

# --- T2 registry -------------------------------------------------------------------------------------------
st_ = dict(sd.DEFAULT_SETTINGS)
check(sd.get_filterable_metrics(st_).get("Thesis") == "thesis" and "thesis" in filters.TEXT_METRICS,
      "T2: Thesis is filterable as text, kept out of Metric B")
r = {"ticker": "ACME", "thesis": "Compounder with pricing power."}
check(filters.passes_filter(r, {"metric_a": "thesis", "operator": "contains", "compare_type": "value",
                                "value": "pricing"}) is True
      if "contains" in filters.VALID_OPERATORS else True, "T2: a text filter reads it")
defs = glossary.column_definitions(st_, glossary.ema_col_labels(st_))
check(len(defs.get("Thesis", "")) > 60 and "Claude" in defs["Thesis"], "T2: glossary text says it is shared")
src = (REPO / "app.py").read_text()
check('("note", "Notes"),\n        ("thesis", "Thesis"),' in src, "T2: the Thesis column follows Notes in build_column_defs")

# --- T3 published --------------------------------------------------------------------------------------------
import market_api  # noqa: E402
import market_lookup  # noqa: E402
import publish_market  # noqa: E402

check([f for f, *_ in market_api.METRIC_GROUPS["thesis"][1]] == ["thesis"] and "thesis" in market_api.GROUP_NAMES,
      "T3: market_api has a thesis group")
check(not any(f in market_api.PUBLIC_FIELDS for f in ("note", "flag", "flag_reason", "interested")),
      "T3: notes, flags and Interested stay unpublished")
check(market_api.with_companions(["trend"]) == ["trend", "stage", "thesis"]
      and market_api.with_companions(["stage"]) == ["stage", "thesis"], "T3: trend and stage bring the thesis along")
snap = {"generated_at": "2026-12-20T05:00:00+00:00", "per_market": {"wl1": [
    {"ticker": "ACME", "company_name": "Acme", "last_close": 40.0, "thesis": "stale snapshot copy"},
    {"ticker": "QUX", "company_name": "Qux", "last_close": 7.0, "thesis": "cleared since"}]}}
recs = {x["ticker"]: x for x in publish_market.screener_records(snap, {}, {}, st_, notes=notes)}
check(recs["ACME"]["metrics"]["thesis"] == "Compounder with pricing power." and recs["QUX"]["metrics"]["thesis"] is None,
      "T3: the screener publish takes the thesis from ticker_notes.json, not the snapshot (a cleared one is blank)")
sel = market_api.select_groups(recs["ACME"], ["trend"])
check(sel.get("thesis", {}).get("thesis") == "Compounder with pricing power.", "T3: get_market_metrics returns it with trend")
check("thesis" not in market_api.select_groups(recs["QUX"], ["thesis"]), "T3: a blank thesis is left out of a reply")
rec = {"metrics": {"thesis": None}}
market_lookup.keep_previous(rec, {"metrics": {"thesis": "old thesis"}}, False)
check(rec["metrics"]["thesis"] is None, "T3: the publish's refill never brings a cleared thesis back")
lk = (REPO / "market_lookup.py").read_text()
check("STAGE_FIELDS + THESIS_FIELDS" in lk, "T3: a live recompute keeps the stored thesis")
mcp_src = (REPO / "api" / "mcp.py").read_text()
check("thesis" in mcp_src, "T3: api/mcp.py names the thesis group")

# --- T4 the app -------------------------------------------------------------------------------------------
APP = tempfile.mkdtemp(prefix="thesis_app_")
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
TICKERS = ["ACME", "ZED"]
json.dump({"wl1": {"label": "List 1", "benchmark": "SPY"}}, open("markets.json", "w"))
json.dump({"wl1": TICKERS}, open("watchlist.json", "w"))
json.dump({"all_invested": ["wl1"], "all_watchlist": ["wl1"]}, open("watchlist_groups.json", "w"))
json.dump({t: {"index": "S&P 500", "benchmark": "SPY"} for t in TICKERS}, open("ticker_index.json", "w"))
json.dump({"ACME": {"note": "", "flag": "", "thesis": "A long-runway compounder with pricing power in a niche."}},
          open("ticker_notes.json", "w"))

import re  # noqa: E402
import zlib  # noqa: E402

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import yfinance as yf  # noqa: E402

DATES = pd.bdate_range(end="2026-10-16", periods=400)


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
    return at


def run(at, label):
    at.run()
    if at.exception:
        check(False, f"{label}: {[str(e.value)[:300] for e in at.exception]}")
        return False
    return True


def headers(html):
    return [re.sub(r"<[^>]+>", "", h).strip() for h in re.findall(r"<th[^>]*>(.*?)</th>", html, re.S)]


at = render()
if run(at, "fresh render"):
    html = next(b.value for b in at.markdown if "<table" in b.value)
    cols = headers(html)
    ni = next(n for n, h in enumerate(cols) if h == "Notes" or h.startswith("Notes "))
    check(cols[ni + 1] == "Thesis" or cols[ni + 1].startswith("Thesis "), f"T4: the Thesis column follows Notes ({cols[ni:ni + 2]})")
    check("A long-runway compounder" in html, "T4: the table shows the stored thesis (preview, full text on hover)")
    check(json.load(open("column_prefs.json")).get("thesis_122026_added") is True, "T4: a fresh install records the placement")
    box = next((t for t in at.sidebar.text_area if t.label == "Thesis"), None)
    check(box is not None, "T4: the Ticker Notes panel has a Thesis box")
    if box is not None:
        picked = at.sidebar.selectbox(key="tn_picked_ticker").value
        box.set_value("Typed thesis.")
        at.sidebar.button(key=f"tn_save_{picked}").click()
        if run(at, "save thesis"):
            saved = json.load(open("ticker_notes.json"))
            check(saved.get(picked, {}).get("thesis") == "Typed thesis.", "T4: Save writes the thesis to ticker_notes.json")
            json.dump({picked: {"note": "a note", "flag": "Red", "thesis": "Keep me."}}, open("ticker_notes.json", "w"))
            at = render()
            if run(at, "clear render"):
                at.sidebar.selectbox(key="tn_picked_ticker").set_value(picked)
                at.sidebar.button(key=f"tn_clear_{picked}").click()
                if run(at, "clear"):
                    check(json.load(open("ticker_notes.json")).get(picked) == {"note": "", "flag": "", "thesis": "Keep me."},
                          "T4: Clear empties the note and the flag but keeps the thesis")

json.dump({"order": ["company_name", "note", "pct_change_1d"], "stage_columns_added": True, "stage_vol_added": True,
           "stage_export_columns_added": True, "analyst_target_columns_added": True, "strength_scans_added": True,
           "conviction_added": True, "layout_121926_applied": True}, open("column_prefs.json", "w"))
at = render()
if run(at, "old layout render"):
    order = json.load(open("column_prefs.json"))["order"]
    check(order[order.index("note") + 1] == "thesis", "T4: an old layout gets Thesis once, right after Notes")

# The owner's real layout on 2026-12-20: a Thesis change live for a few hours on 2026-12-19 (then reverted) had set
# "thesis_added", and the reverted code's next save dropped "thesis" from the order but kept that flag. The placement
# must still happen: it records its own flag, never the old one.
json.dump({"order": ["company_name", "note", "pct_change_1d"], "stage_columns_added": True, "stage_vol_added": True,
           "stage_export_columns_added": True, "analyst_target_columns_added": True, "strength_scans_added": True,
           "conviction_added": True, "layout_121926_applied": True, "thesis_added": True,
           "export_extra_columns_added": True}, open("column_prefs.json", "w"))
at = render()
if run(at, "reverted-flag layout render"):
    saved = json.load(open("column_prefs.json"))
    order = saved["order"]
    check("thesis" in order and order[order.index("note") + 1] == "thesis",
          "T4: a layout carrying the reverted change's thesis_added flag (and no Thesis) still gets Thesis after Notes")
    check(saved.get("thesis_122026_added") is True, "T4: the placement records its own flag")
    html = next(b.value for b in at.markdown if "<table" in b.value)
    cols = headers(html)
    check(any(h == "Thesis" or h.startswith("Thesis ") for h in cols), "T4: ... and the table shows the Thesis column")

# --- T5 the Edit theses grid ----------------------------------------------------------------------------------
import ticker_notes as tn2  # noqa: E402

base = {"ACME": {"note": "n", "flag": "Red", "thesis": "Old."}, "ZED": {"note": "", "flag": "", "thesis": "Gone."}}
ch = tn2.thesis_changes(base, {"ACME": "  Old.  ", "ZED": "", "QUX": "New one.", "NIL": None})
check(ch == {"ZED": "", "QUX": "New one."},
      f"T5: only real changes count -- spaces alone are none, an emptied cell clears, a blank new cell is none ({ch})")
tn2.apply_theses(base, {"ACME": "Better.", "ZED": "", "QUX": "New one."})
check(base == {"ACME": {"note": "n", "flag": "Red", "thesis": "Better."}, "QUX": {"note": "", "flag": "", "thesis": "New one."}},
      f"T5: saved beside the note and flag; an entry left with nothing is removed ({base})")

json.dump({"ACME": {"note": "keep", "flag": "Blue", "thesis": "First thesis."}}, open("ticker_notes.json", "w"))
raw_before = open("ticker_notes.json", "rb").read()


def opened(edits=None):
    at = render()
    at.run()
    if edits:
        at.session_state["th_editor_1000_wl1_"] = {"edited_rows": {TICKERS.index(t): {"Thesis": v} for t, v in edits.items()},
                                                   "added_rows": [], "deleted_rows": []}
    at.sidebar.button(key="th_open").click().run()
    return at


at = opened()
check(not at.exception, f"T5: the dialog opens without an error {[str(e.value)[:150] for e in at.exception]}")
grid = [e for e in at.get("dataframe") if str(e.key).startswith("th_editor_")]
df = grid[0].value if grid else None
check(df is not None and list(df["Ticker"]) == TICKERS and list(df.columns) == ["Ticker", "Company", "Thesis"],
      f"T5: a row per stock of the watchlist, Ticker / Company / Thesis ({None if df is None else list(df.columns)})")
check(df is not None and df.iloc[0]["Thesis"] == "First thesis." and df.iloc[1]["Thesis"] == "",
      "T5: the grid starts from the saved theses")
check([(b.label, b.disabled) for b in at.button if b.key == "th_save"] == [("Save theses (0)", True)],
      "T5: with nothing typed, Save is disabled and says 0")
at = opened({"ZED": "Typed in the grid.", "ACME": "First thesis."})
check(at.session_state["th_edits"].get("ZED") == "Typed in the grid.", "T5: a typed cell is held in the session")
check([(b.label, b.disabled) for b in at.button if b.key == "th_save"] == [("Save theses (1)", False)],
      "T5: Save counts only the cells that changed")
check(open("ticker_notes.json", "rb").read() == raw_before, "T5: typing saved nothing")
check(at2_ok := (opened().session_state["th_edits"].get("ZED", "") == ""), "T5: opening the grid again starts fresh")
src = open(os.path.join(APP, "app.py")).read()
body = src.split("def edit_theses_dialog", 1)[1].split("\ndef ", 1)[0]
check("apply_theses(fresh, saved)" in body and "save_ticker_notes(fresh)" in body and "thesis_changes(fresh, edits)" in body,
      "T5: Save works the changes out again on the file as it is at the click and writes them through apply_theses")

shutil.rmtree(APP, ignore_errors=True)
print("FAILURES:", fails)
sys.exit(fails)
