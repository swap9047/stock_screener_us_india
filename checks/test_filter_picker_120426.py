"""The Filters panel: pick one column, then its value (owner, 2026-12-04).

Nothing is listed up front. A column with a fixed value set (Trend, Conviction, Stage S1-S4...) takes any of several
picked values; a number column takes an operator and one number; a moving average takes Above / Below the close.
What is added is listed with a Remove button, all filters AND together, and the Filters label counts them. They are
kept in session_state per tab (not saved).

  F1  quick_filters: the column menu (what is offered, in what form, what is left out)
  F2  quick_filters.passes: every kind against invented rows, missing values failing closed
  F3  the rendered tab: picking, adding, combining, removing; a bad number adds nothing

Offline: invented tickers, no data files, no network.
"""

import json
import os
import re
import shutil
import sys
import tempfile
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import stage_analysis as sa  # noqa: E402

fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


# --- F1 / F2 ------------------------------------------------------------------------------------------------
import quick_filters as qf  # noqa: E402

METRICS = {"Last Close": "last_close", "10 WEMA": "ema10", "200 DSMA": "ema200", "RSI-D": "rsi14_daily",
           "Trend": "trend", "Stage": "stage", "Conviction": "conviction", "Notes": "note",
           "Company Name": "company_name", "Market Cap": "market_cap", "Stage Weeks": "stage_weeks"}
choices = qf.column_choices(METRICS)
by = {c[0]: c[1:] for c in choices}
check(by.get("Price vs 10 WEMA") == ("ema", "ema10") and by.get("Price vs 200 DSMA") == ("ema", "ema200"),
      "F1: an average level is offered as Price vs <average>")
check("10 WEMA" not in by and "200 DSMA" not in by, "F1: the raw average levels are not offered")
check(by.get("Stage (S1-S4)") == ("stage", "stage") and "Stage" not in by, "F1: Stage is offered as S1-S4")
check(by.get("Trend") == ("cat", "trend") and by.get("Conviction") == ("cat", "conviction"), "F1: a fixed-value column is a pick-list")
check(by.get("RSI-D") == ("num", "rsi14_daily") and by.get("Market Cap") == ("num", "market_cap"), "F1: a number column is operator + number")
check("Notes" not in by and "Company Name" not in by, "F1: text-only columns are left out")
check(by.get("Stage Weeks (weeks in current stage)") == ("num", "stage_weeks"), "F1: Stage Weeks is a number filter, named for what it counts")
check(qf.options_for("stage", "stage") == ["S1", "S2", "S3", "S4"], "F1: Stage choices are S1..S4")
check(qf.options_for("cat", "conviction") == ["High", "Medium", "Low"], "F1: Conviction choices are High / Medium / Low")

ROW = {"last_close": 100.0, "ema10": 90.0, "ema200": 110.0, "rsi14_daily": 55.0, "trend": "Uptrend",
       "stage": "S2 Advancing", "conviction": "High", "market_cap": 5e9}
def P(spec, row=ROW):
    return qf.passes(row, spec)
check(P(qf.make_ema("x", "ema10", "Above")[0]) and not P(qf.make_ema("x", "ema10", "Below")[0]), "F2: close above the 10-week average")
check(P(qf.make_ema("x", "ema200", "Below")[0]) and not P(qf.make_ema("x", "ema200", "Above")[0]), "F2: close below the 200-day average")
check(P(qf.make_ema("x", "ema10", "Above")[0], {**ROW, "last_close": 90.0}), "F2: Above includes a close equal to the average (the old box's rule)")
check(not P(qf.make_ema("x", "ema10", "Above")[0], {**ROW, "ema10": None}) and not P(qf.make_ema("x", "ema10", "Below")[0], {**ROW, "ema10": None}),
      "F2: no average value fails both Above and Below")
for op, num, want in [(">", "50", True), (">", "55", False), (">=", "55", True), ("<", "55", False), ("<=", "55", True),
                      ("==", "55", True), (">", "4Cr", False), ("<", "1,00,00,000", True)]:
    spec, err = qf.make_num("RSI-D", "rsi14_daily", op, num)
    got = P(spec) if spec else None
    check(spec is not None and got == want, f"F2: RSI-D {op} {num} is {want}")
spec, _ = qf.make_num("Market Cap", "market_cap", ">", "4Cr")
check(P(spec), "F2: a Cr threshold is read (5e9 > 4Cr)")
for bad in ["", "abc", "  ", "5 apples"]:
    spec, err = qf.make_num("RSI-D", "rsi14_daily", ">", bad)
    check(spec is None and err, f"F2: {bad!r} is refused with a message")
check(qf.make_num("RSI-D", "rsi14_daily", "~", "5")[0] is None, "F2: an unknown operator is refused")
check(not P(qf.make_num("RSI-D", "rsi14_daily", ">", "1")[0], {**ROW, "rsi14_daily": None}), "F2: a missing number fails")
wk, _ = qf.make_num("Stage Weeks", "stage_weeks", ">=", "8")
check(P(wk, {**ROW, "stage_weeks": 8}) and not P(wk, {**ROW, "stage_weeks": 7}) and not P(wk, {**ROW, "stage_weeks": None}),
      "F2: Stage Weeks >= 8 keeps 8+ weeks in the stage; a stock with no count fails")
t, _ = qf.make_cat("Trend", "trend", ["Uptrend", "Strong Uptrend"])
check(P(t) and not P(t, {**ROW, "trend": "Downtrend"}) and not P(t, {**ROW, "trend": None}), "F2: a category matches ANY picked value")
check(qf.make_cat("Trend", "trend", [])[0] is None, "F2: an empty pick is refused, never match-everything")
st_, _ = qf.make_cat("Stage (S1-S4)", "stage", ["S2", "S4"], kind="stage")
check(P(st_) and P(st_, {**ROW, "stage": "S4 Decline"}) and not P(st_, {**ROW, "stage": "S1 Accumulation"})
      and not P(st_, {**ROW, "stage": "Unknown"}) and not P(st_, {**ROW, "stage": None}), "F2: Stage matches the S-code; none / Unknown fails")
check(qf.passes_all(ROW, []) and qf.passes_all(ROW, [t, st_]) and not qf.passes_all(ROW, [t, qf.make_cat("Conviction", "conviction", ["Low"])[0]]),
      "F2: specs combine by AND, none means every row")
check(not qf.passes(ROW, {"kind": "bogus"}) and not qf.passes(ROW, {}), "F2: a malformed spec fails, never raises")
_cl = qf.clean_specs([t, "x", {"kind": "bogus"}, None, {"kind": "num"}])
check([x["kind"] for x in _cl] == [t["kind"], "num"] and all(_cl[0].get(k) == v for k, v in t.items()) and all(x.get("id") for x in _cl),
      "F2: session data of the wrong shape is dropped (the rest keeps its fields and gets an id)")
check(qf.describe(t) == "Trend is Uptrend / Strong Uptrend" and qf.describe(qf.make_num("RSI-D", "rsi14_daily", ">=", "50")[0]) == "RSI-D >= 50"
      and qf.describe(qf.make_ema("Price vs 10 WEMA", "ema10", "Above")[0]) == "Price vs 10 WEMA: Above", "F2: the rows read plainly")

# --- F3 the rendered tab ---------------------------------------------------------------------------------------
GROUPS = {"strength": ["Scan A", "Scan B", "Scan C", "Scan D", "Scan E", "Scan F"]}
TICKERS = ["ACME.NS", "ZED.NS", "MID.NS", "NOS.NS"]
stage = {"meta": {}, "tickers": {
    # ACME: Positive-by-export, 6 strength scans -> High, S2.  ZED: poor, no scans -> Low, S4.
    # MID: neutral words, 3 strength scans -> Medium, S2.  NOS: not in the export at all (no Stage).
    "ACME.NS": {"stage": "S2 Advancing", "curr_result": "Excellent", "curr_mgmt": "Optimistic",
                "scans": GROUPS["strength"], "scan_count": 6, "uploaded": "2026-12-04"},
    "ZED.NS": {"stage": "S4 Decline", "curr_result": "Poor", "curr_mgmt": "Bearish", "scans": [], "scan_count": 0,
               "uploaded": "2026-12-04"},
    "MID.NS": {"stage": "S2 Advancing", "curr_result": "Average", "curr_mgmt": "Neutral",
               "scans": ["Scan A", "Scan B", "Scan C"], "scan_count": 3, "uploaded": "2026-12-04"}}}
# NOS has no Stage and no scans, so Conviction falls back to the price rule and grades it Medium too.
EXPECT_CONV = {"ACME.NS": "High", "ZED.NS": "Low", "MID.NS": "Medium", "NOS.NS": "Medium"}

APP = tempfile.mkdtemp(prefix="quickfilters_")
shutil.rmtree(APP)
shutil.copytree(REPO, APP, ignore=shutil.ignore_patterns(
    ".git", "*.json", ".env", "__pycache__", "data", "checks", "docs", ".claude", ".agents", ".github", ".devcontainer"))
os.chdir(APP)
sys.path[:] = [p for p in sys.path if p != str(REPO)]
sys.path.insert(0, APP)
for _name in [n for n, m in sys.modules.items() if str(getattr(m, "__file__", "") or "").startswith(str(REPO))]:
    del sys.modules[_name]
for k in ("DATA_REPO_TOKEN", "GITHUB_TOKEN", "DISCORD_WEBHOOK_URL", "GEMINI_API_KEY", "AUTH_USERNAME", "AUTH_PASSWORD"):
    os.environ[k] = ""
os.environ["SKIP_GITHUB_PULL"] = "1"

json.dump({"wl1": {"label": "List 1", "benchmark": "^CRSLDX"}}, open("markets.json", "w"))
json.dump({"wl1": TICKERS}, open("watchlist.json", "w"))
json.dump({"all_invested": ["wl1"], "all_watchlist": ["wl1"]}, open("watchlist_groups.json", "w"))
json.dump({t: {"index": "Nifty 500", "benchmark": "^CRSLDX"} for t in TICKERS}, open("ticker_index.json", "w"))
json.dump(stage, open("stage_analysis.json", "w"))
json.dump({"scan_groups": GROUPS}, open("settings.json", "w"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import yfinance as yf  # noqa: E402

DATES = pd.bdate_range(end="2026-12-03", periods=400)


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


def shown(at):
    html = next((b.value for b in at.markdown if "<table" in b.value), "")
    return {t for t in TICKERS if re.search(rf">{re.escape(t)}<", html)}


def filters_label(at):
    return next((e.label for e in at.expander if e.label.startswith("Filters")), None)


def active(at):
    """The count the caption under the Filters box states (0 when there is none): the box's own title no longer
    carries it, because a changing title collapsed the box."""
    for m in at.caption:
        hit = re.match(r"(\d+) filters? active", m.value)
        if hit:
            return int(hit.group(1))
    return 0


def spec_ids(at):
    return [x["id"] for x in at.session_state["qf_specs_wl1"]]


def fresh():
    at = AppTest.from_file(os.path.join(APP, "app.py"), default_timeout=600)
    at.session_state["authenticated"] = True
    at.session_state["main_tabs"] = "List 1"
    return at


def sel(at, key):
    return next((w for w in at.selectbox if w.key == key), None)


def add_filter(at, column, value_key=None, value=None, op=None, add=True):
    """Drive the panel as a person does: pick the column, set its value, press Add."""
    sel(at, "qf_col_wl1").set_value(column).run()
    if op is not None:
        sel(at, f"qf_op_wl1_{column}").set_value(op)
    if value_key is not None:
        w = next((w for w in list(at.multiselect) + list(at.text_input) + list(at.selectbox) if w.key == value_key), None)
        w.set_value(value)
    if add:
        next(b for b in at.button if b.key == "qf_add_wl1").click()
    at.run()
    return at


at = fresh()
at.run()
check(not at.exception, f"F3: the app renders ({[str(e.value)[:200] for e in at.exception]})")
check(shown(at) == set(TICKERS) and filters_label(at) == "Filters" and active(at) == 0,
      f"F3: nothing picked shows every stock and no active count ({sorted(shown(at))}, {filters_label(at)})")
picker = sel(at, "qf_col_wl1")
check(picker is not None and picker.value == "Choose a column...", "F3: the picker starts on 'Choose a column...'")
opts = picker.options
check(opts[0] == "Choose a column..." and "Conviction" in opts and "Stage (S1-S4)" in opts and "RSI-D" in opts
      and any(o.startswith("Price vs ") for o in opts), f"F3: the menu lists the columns ({len(opts)} entries)")
check(not any(w.key and w.key.startswith(("qf_val_", "qf_num_", "qf_side_")) for w in list(at.multiselect) + list(at.text_input) + list(at.selectbox)),
      "F3: no value control until a column is picked")
check(not any(b.key == "qf_add_wl1" for b in at.button), "F3: no Add button until a column is picked")

# Conviction: multi-select
at = fresh(); at.run()
sel(at, "qf_col_wl1").set_value("Conviction").run()
box = next((m for m in at.multiselect if m.key == "qf_val_wl1_Conviction"), None)
check(box is not None and box.options == ["High", "Medium", "Low"], "F3: Conviction shows a multi-select of High / Medium / Low")
at = fresh(); at.run()
at = add_filter(at, "Conviction", "qf_val_wl1_Conviction", ["High"])
check(shown(at) == {"ACME.NS"} and active(at) == 1,
      f"F3: Conviction High keeps ACME, 1 active ({sorted(shown(at))}, {filters_label(at)})")
check(sel(at, "qf_col_wl1").value == "Choose a column...", "F3: the picker is back to nothing chosen after Add")
listed = " ".join(m.value for m in at.markdown)
check("Conviction is High" in listed, "F3: the filter is listed as a row")

# the same session: a second filter combines by AND
at = add_filter(at, "Stage (S1-S4)", "qf_val_wl1_Stage (S1-S4)", ["S2", "S4"])
check(shown(at) == {"ACME.NS"} and active(at) == 2,
      f"F3: Conviction High AND Stage S2/S4 keeps ACME, 2 active ({sorted(shown(at))}, {filters_label(at)})")
# remove the first
next(b for b in at.button if b.key == f"qf_rm_wl1_{spec_ids(at)[0]}").click(); at.run()
check(shown(at) == {"ACME.NS", "MID.NS", "ZED.NS"} and active(at) == 1,
      f"F3: removing Conviction leaves Stage S2/S4 ({sorted(shown(at))}, {filters_label(at)})")
next(b for b in at.button if b.key == "qf_clear_wl1").click(); at.run()
check(shown(at) == set(TICKERS) and active(at) == 0, "F3: Clear all filters shows every stock again")

# Medium keeps the no-Stage stock too; Low alone; several values
for vals, want in [(["Medium"], {"MID.NS", "NOS.NS"}), (["High", "Low"], {"ACME.NS", "ZED.NS"})]:
    at = fresh(); at.run()
    at = add_filter(at, "Conviction", "qf_val_wl1_Conviction", vals)
    check(shown(at) == want, f"F3: Conviction {vals} keeps {sorted(want)} ({sorted(shown(at))})")
at = fresh(); at.run()
at = add_filter(at, "Stage (S1-S4)", "qf_val_wl1_Stage (S1-S4)", ["S2"])
check(shown(at) == {"ACME.NS", "MID.NS"}, f"F3: Stage S2 drops the stock with no Stage ({sorted(shown(at))})")

# numbers: operator + one number
at = fresh(); at.run()
at = add_filter(at, "Last Close", "qf_num_wl1_Last Close", "0", op=">")
check(shown(at) == set(TICKERS) and active(at) == 1, f"F3: Last Close > 0 keeps all, 1 active ({sorted(shown(at))})")
at = fresh(); at.run()
at = add_filter(at, "Last Close", "qf_num_wl1_Last Close", "1,000,000", op=">")
check(shown(at) == set() and "Showing 0 of 4 tickers" in " ".join(m.value for m in at.markdown),
      f"F3: Last Close > 1,000,000 keeps none, and the count line follows ({sorted(shown(at))})")
at = fresh(); at.run()
at = add_filter(at, "Last Close", "qf_num_wl1_Last Close", "abc", op=">")
check(shown(at) == set(TICKERS) and filters_label(at) == "Filters" and any("not a number" in w.value for w in at.warning),
      f"F3: a bad number adds nothing and says so ({filters_label(at)}, {[w.value[:60] for w in at.warning]})")
at = fresh(); at.run()
at = add_filter(at, "Conviction", "qf_val_wl1_Conviction", [])
check(filters_label(at) == "Filters" and any("at least one" in w.value for w in at.warning), "F3: an empty value pick adds nothing and says so")

# a moving average: Above / Below, against the snapshot's own rows
import stock_data as sd3  # noqa: E402
snap_rows = {r["ticker"]: r for rows in _per_market.values() for r in rows}
ema_label = next(o for o in opts if o.startswith("Price vs ") and o.endswith("DSMA") and "200" in o)
for side in ["Above", "Below"]:
    at = fresh(); at.run()
    at = add_filter(at, ema_label, f"qf_side_wl1_{ema_label}", side)
    exp = {t for t, r in snap_rows.items() if r.get("ema200") is not None and r.get("last_close") is not None
           and ((r["last_close"] >= r["ema200"]) if side == "Above" else (r["last_close"] < r["ema200"]))}
    check(shown(at) == exp & set(TICKERS), f"F3: {ema_label} {side} matches the snapshot's own rows ({sorted(shown(at))} vs {sorted(exp)})")

# --- F4: stays open, one line, OR joins (owner, 2026-12-04) -------------------------------------------------------
def seg(at, spec_id):
    return next((w for w in at.segmented_control if w.key == f"qf_join_wl1_{spec_id}"), None)


def line_blocks(at):
    """Each line of the wl1 Filters box as {widget keys / markdown text in it}: a line is one flex block of columns."""
    box = next((e for e in at.expander if e.label == "Filters"
                and any(getattr(w, "key", None) == "qf_col_wl1" for blk in e.children.values()
                        for col in getattr(blk, "children", {}).values() for w in getattr(col, "children", {}).values())), None)
    lines = []
    for blk in (box.children.values() if box is not None else []):
        if getattr(blk, "type", None) != "flex_container":
            continue
        cells = set()
        for col in blk.children.values():
            for w in getattr(col, "children", {}).values():
                cells.add(getattr(w, "key", None) or getattr(w, "value", None))
        lines.append(cells)
    return lines


# the title never changes, so the box is never rebuilt (a changed title collapsed it)
at = fresh(); at.run()
titles = [filters_label(at)]
at = add_filter(at, "Conviction", "qf_val_wl1_Conviction", ["High"]); titles.append(filters_label(at))
at = add_filter(at, "Stage (S1-S4)", "qf_val_wl1_Stage (S1-S4)", ["S4"]); titles.append(filters_label(at))
ids = spec_ids(at)
check(len(ids) == 2 and seg(at, ids[0]) is None and seg(at, ids[1]) is not None and seg(at, ids[1]).value == "AND",
      "F4: the first row has no join control; the second defaults to AND")
check(shown(at) == set() and active(at) == 2, f"F4: Conviction High AND Stage S4 matches nobody ({sorted(shown(at))})")
seg(at, ids[1]).set_value("OR").run()
check(shown(at) == {"ACME.NS", "ZED.NS"}, f"F4: switching the second row to OR keeps either ({sorted(shown(at))})")
titles.append(filters_label(at))
cap = next((m.value for m in at.caption if "active:" in m.value), "")
check(cap == "2 filters active: (Conviction is High OR Stage (S1-S4) is S4)", f"F4: the caption summarises the group ({cap!r})")
at = add_filter(at, "Conviction", "qf_val_wl1_Conviction", ["Low"]); titles.append(filters_label(at))
ids = spec_ids(at)
check(shown(at) == {"ZED.NS"} and seg(at, ids[2]).value == "AND", f"F4: a third criterion defaults to AND: (High OR S4) AND Low ({sorted(shown(at))})")
cap = next((m.value for m in at.caption if "active:" in m.value), "")
check(cap == "3 filters active: (Conviction is High OR Stage (S1-S4) is S4) AND Conviction is Low", f"F4: ...and the caption parenthesises only the group ({cap!r})")
# removing the middle row: the neighbours keep their own joins and widgets follow the ids
mid = ids[1]
next(b for b in at.button if b.key == f"qf_rm_wl1_{mid}").click(); at.run(); titles.append(filters_label(at))
left = spec_ids(at)
check(left == [ids[0], ids[2]] and seg(at, ids[2]).value == "AND" and shown(at) == set(),
      f"F4: removing the middle row keeps the others and their joins ({left}, {sorted(shown(at))})")
# removing the first row while the second is OR: the new first row reads AND
at = fresh(); at.run()
at = add_filter(at, "Conviction", "qf_val_wl1_Conviction", ["High"])
at = add_filter(at, "Stage (S1-S4)", "qf_val_wl1_Stage (S1-S4)", ["S4"])
ids = spec_ids(at); seg(at, ids[1]).set_value("OR").run()
next(b for b in at.button if b.key == f"qf_rm_wl1_{ids[0]}").click(); at.run()
check(spec_ids(at) == [ids[1]] and at.session_state["qf_specs_wl1"][0]["join"] == "AND" and shown(at) == {"ZED.NS"},
      f"F4: removing the first row leaves the next one AND ({sorted(shown(at))})")
next(b for b in at.button if b.key == "qf_clear_wl1").click(); at.run(); titles.append(filters_label(at))
check(set(titles) == {"Filters"}, f"F4: the Filters title never changes, so the box is never rebuilt ({titles})")

# one line: the add row's controls and each listed row sit in a single block of columns
at = fresh(); at.run()
at = add_filter(at, "Last Close", "qf_num_wl1_Last Close", "0", op=">", add=False)
lines = line_blocks(at)
check(any({"qf_col_wl1", "qf_op_wl1_Last Close", "qf_num_wl1_Last Close", "qf_add_wl1"} <= ln for ln in lines),
      f"F4: column, operator, number and Add share one line ({lines})")
at = fresh(); at.run()
at = add_filter(at, "Conviction", "qf_val_wl1_Conviction", ["High"])
lines = line_blocks(at)
check(any("Conviction is High" in ln and any(isinstance(k, str) and k.startswith("qf_rm_wl1_") for k in ln) for ln in lines),
      f"F4: a listed filter's text and its remove button share one line ({lines})")
at = add_filter(at, "Stage (S1-S4)", "qf_val_wl1_Stage (S1-S4)", ["S4"])
lines = line_blocks(at)
check(sum(1 for ln in lines if any(isinstance(k, str) and k.startswith("qf_rm_wl1_") for k in ln)) == 2
      and any(any(isinstance(k, str) and k.startswith("qf_join_wl1_") for k in ln) for ln in lines)
      and any({"qf_col_wl1"} <= ln for ln in lines), "F4: one line per listed filter, then the add line")

# --- F5: Save as scan ---------------------------------------------------------------------------------------
RULES_PATH = os.path.join(APP, "alerts_config.json")


def saved_rules():
    return json.load(open(RULES_PATH)) if os.path.exists(RULES_PATH) else []


def click(at, key):
    next(b for b in at.button if b.key == key).click()
    at.run()
    return at


def name_box(at):
    return next((w for w in at.text_input if w.key == "qf_scanname_wl1"), None)


at = fresh(); at.run()
check(name_box(at) is None and not any(b.key == "qf_savescan_wl1" for b in at.button), "F5: no Save as scan until there is a filter")
at = add_filter(at, "Conviction", "qf_val_wl1_Conviction", ["High"])
at = add_filter(at, "Stage (S1-S4)", "qf_val_wl1_Stage (S1-S4)", ["S4"])
seg(at, spec_ids(at)[1]).set_value("OR").run()
check(name_box(at) is not None and any(b.key == "qf_savescan_wl1" for b in at.button), "F5: a name box and Save as scan appear with the filters")
at = click(at, "qf_savescan_wl1")
check(saved_rules() == [] and any("name" in w.value.lower() for w in list(at.warning) + list(at.error)),
      f"F5: a blank name saves nothing and says why ({[w.value for w in at.warning]})")
check(active(at) == 2 and shown(at) == {"ACME.NS", "ZED.NS"}, "F5: ...and the filters are untouched")
name_box(at).set_value("Scan A").run()
at = click(at, "qf_savescan_wl1")
rules = saved_rules()
check(len(rules) == 1 and rules[0]["name"] == "Scan A" and rules[0]["scope"] == "wl1" and rules[0]["schedule"]["type"] == "none"
      and rules[0]["enabled"] is True and rules[0]["conditions"][0]["type"] == "any",
      f"F5: Save as scan writes a Scan-only rule for this tab ({[r.get('name') for r in rules]})")
check(any("Scan A" in m.value for m in list(at.success)), f"F5: it says the scan was saved ({[m.value for m in at.success]})")
check(active(at) == 2 and filters_label(at) == "Filters", "F5: the filters stay in place and the box title is unchanged")
scan_pick = next((m for m in at.multiselect if m.key == "f_scans_wl1"), None)
check(scan_pick is not None and any(o.startswith("Scan A [") for o in scan_pick.options), "F5: the scan is offered in Filter by Saved Scans / Alerts")
# the saved scan alone selects what the panel did
at = click(at, "qf_clear_wl1")
check(shown(at) == set(TICKERS), "F5: cleared, every stock shows")
scan_pick = next(m for m in at.multiselect if m.key == "f_scans_wl1")
scan_pick.set_value([next(o for o in scan_pick.options if o.startswith("Scan A ["))]).run()
check(shown(at) == {"ACME.NS", "ZED.NS"}, f"F5: the scan filters exactly like the panel did ({sorted(shown(at))})")
# a duplicate name is refused
at = fresh(); at.run()
at = add_filter(at, "Conviction", "qf_val_wl1_Conviction", ["Low"])
name_box(at).set_value("scan a").run()
at = click(at, "qf_savescan_wl1")
check(len(saved_rules()) == 1 and any("already" in w.value.lower() for w in list(at.warning) + list(at.error)),
      "F5: a name already in use is refused and nothing is overwritten")
name_box(at).set_value("Scan Low").run()
at = click(at, "qf_savescan_wl1")
check([r["name"] for r in saved_rules()] == ["Scan A", "Scan Low"], "F5: a second, differently named scan is added beside the first")

# --- F6: review fixes ------------------------------------------------------------------------------------------
def search_box(at):
    return next((w for w in at.text_input if w.key == "search_wl1"), None)


at = fresh(); at.run()
search_box(at).set_value("ACME").run()
at = add_filter(at, "Conviction", "qf_val_wl1_Conviction", ["High"])
check(search_box(at).value == "ACME" and shown(at) == {"ACME.NS"}, "F6: the ticker search survives adding a filter")
at = add_filter(at, "Stage (S1-S4)", "qf_val_wl1_Stage (S1-S4)", ["S2"])
click(at, f"qf_rm_wl1_{spec_ids(at)[0]}")
check(search_box(at).value == "ACME" and active(at) == 1, f"F6: removing a filter keeps the typed ticker search ({search_box(at).value!r})")
click(at, "qf_clear_wl1")
check(search_box(at).value == "ACME" and active(at) == 0 and shown(at) == {"ACME.NS"},
      f"F6: Clear all filters keeps it too ({search_box(at).value!r})")

at = fresh(); at.run()
at = add_filter(at, "RSI-D", "qf_num_wl1_RSI-D", "abc", op=">")
check(any("not a number" in w.value for w in at.warning), "F6: a bad number is warned about")
sel(at, "qf_col_wl1").set_value("Last Close").run()
check(not any("not a number" in w.value for w in at.warning), "F6: the warning does not follow to another column")


def advanced_index(at):
    """Where the Advanced filters expander sits among its siblings: a caption that comes and goes above it moves
    it, and an unkeyed expander whose place changes is rebuilt (an open one closes)."""
    def walk(node):
        kids = getattr(node, "children", None)
        if not isinstance(kids, dict):
            return None
        for k, c in kids.items():
            if getattr(c, "label", "").startswith("Advanced filters (saved") and any(
                    getattr(x, "label", "") == "Filters" for x in kids.values()):
                return list(kids).index(k) - [i for i, x in enumerate(kids.values()) if getattr(x, "label", "") == "Filters"][0]
        for c in kids.values():
            r = walk(c)
            if r is not None:
                return r
        return None
    return walk(at.main)


at = fresh(); at.run()
before = advanced_index(at)
at = add_filter(at, "Conviction", "qf_val_wl1_Conviction", ["High"])
after = advanced_index(at)
check(before is not None and before == after, f"F6: the Advanced filters box keeps its place when a filter is added ({before} -> {after})")

os.chdir(REPO)
print("FAILURES:", fails)
sys.exit(fails)
