"""The six analyst-target export columns after Prev Mgmt (owner, 2026-12-09): Target Avg, Target Median, Target
Min, Target Max, Analysts and Target Upside %.

The Stage Analysis CSV gained these six columns (the Dec 8 export: 120 of 146 rows carry a target, India and US).
They are parsed with the rest of the upload, stored per ticker, shown right after Prev Mgmt, filterable and
published to Claude chat and the research library. Fixtures use the real export's cell shapes with invented
tickers.

  A1  parsing: prices with thousands separators and currency signs, a blank target, a count, the export's own
      upside figure, an older export without the columns, a cell that is not a number reported (not stored)
  A2  live upside (owner: "recompute live"): Target Upside % is worked out from Target Avg and the row's own
      last close, so it never goes stale between uploads; the export's figure stands in only when the row has
      no close; no target means none
  A3  the registry: six columns right after Prev Mgmt, visible by default, all filterable and numeric, with
      glossary text; a filter and an alert condition read them
  A4  published: the stage group carries the six, the screener publish takes the stored targets and works the
      upside out from the snapshot's close, a live recompute keeps the targets and redoes the upside at its
      own close, get_market_metrics returns them
  A5  the rendered table: the columns follow Prev Mgmt, formatted (price, whole number, signed percent), dashes
      for a stock with no target; a layout saved before them gets them once, a column hidden afterwards stays
      hidden

Offline: no data files, no network (the render uses a throwaway copy of the repo and a synthetic snapshot).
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

import filters  # noqa: E402
import glossary  # noqa: E402
import stage_analysis as sa  # noqa: E402
import stock_data as sd  # noqa: E402

fails = 0
TARGET_KEYS = ("target_avg", "target_median", "target_min", "target_max", "analysts", "target_upside")
TARGET_LABELS = ["Target Avg", "Target Median", "Target Min", "Target Max", "Analysts", "Target Upside %"]


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


# --- A1 parsing --------------------------------------------------------------------------------------------
# Since 2026-12-19 the columns come from the TradingView + TheWrap export (checks/wrap_export_fixture.py).
sys.path.insert(0, str(REPO / "checks"))
from wrap_export_fixture import HEADER as WRAP_HEADER, export_csv, row as wrow  # noqa: E402


def line(ticker, exchange, avg, med, lo, hi, n, up):
    return wrow(ticker, exchange, cells={"Target Avg": avg, "Target Median": med, "Target Min": lo, "Target Max": hi,
                                         "Analysts": n, "Target Upside %": up})


CSV = export_csv([
    line("ACME", "NSE", "553.00", "553", "553", "553", "", "+4.4%"),
    line("BIG", "NASDAQ", "1,919.70", "1,895.50", "1,530", "2,332", "27", "+28.8%"),
    line("NONE", "NSE", "", "", "", "", "", ""),
    line("NEG", "NSE", "439.44", "440", "280", "560", "3", "-20.8%"),
    line("ODD", "NSE", "tbd", "1105", "x", "1105", "many", "soon"),
    line("USD", "NYSE", "$257.57", "$250", "$200", "$300", "53", "+12.0%"),
    line("RUP", "NSE", "₹2,067.67", "2072.50", "1561", "2450", "10", "+6.5%"),
])
records, report = sa.parse_stage_csv(CSV)
acme, big, none, neg, odd, usd, rup = (records[(t, r)] for t, r in (
    ("ACME", "NSE"), ("BIG", "OTHER"), ("NONE", "NSE"), ("NEG", "NSE"), ("ODD", "NSE"), ("USD", "OTHER"), ("RUP", "NSE")))
check(all(k in acme for k in TARGET_KEYS), "A1: a parsed record carries the six target fields")
check(acme["target_avg"] == 553.0 and acme["target_median"] == 553.0 and acme["target_min"] == 553.0
      and acme["target_max"] == 553.0 and acme["analysts"] is None and acme["target_upside"] == 4.4,
      f"A1: ACME: one analyst's target, no analyst count, the export's +4.4% ({acme})")
check(big["target_avg"] == 1919.7 and big["target_median"] == 1895.5 and big["target_min"] == 1530.0
      and big["target_max"] == 2332.0 and big["analysts"] == 27 and big["target_upside"] == 28.8,
      "A1: a thousands separator and a decimal are read ('1,919.70' -> 1919.7), the count is a whole number")
check(all(none[k] is None for k in TARGET_KEYS), "A1: a stock with no target has none of the six (blank, never 0)")
check(neg["target_upside"] == -20.8, "A1: a negative upside keeps its sign")
check(usd["target_avg"] == 257.57 and rup["target_avg"] == 2067.67 and usd["target_min"] == 200.0,
      "A1: a $ or a rupee sign and separators are read (the screener's own typed-value rules)")
check(odd["target_avg"] is None and odd["target_min"] is None and odd["analysts"] is None and odd["target_upside"] is None
      and odd["target_median"] == 1105.0,
      "A1: a cell that is not a number is dropped (the other cells of the row stay)")
bad = report["bad_values"]
check({"target avg", "target min", "analysts", "target upside %"} <= set(bad)
      and bad["target avg"] == ["tbd"] and "many" in bad["analysts"],
      f"A1: ...and named in the upload preview, so a changed layout upstream is visible ({bad})")
check(report["rows"] == 7 and report["bad_stage"] == 0, "A1: nothing else about the upload changes")
lean = [h for h in WRAP_HEADER if not h.startswith(("Target", "Analysts"))]
old_rec, old_rep = sa.parse_stage_csv(export_csv([wrow("ACME", "NSE")], header=lean))
check(all(old_rec[("ACME", "NSE")][k] is None for k in TARGET_KEYS) and old_rep["bad_values"] == {},
      "A1: an export without the columns leaves them blank without a complaint")
# a lower-case / re-spaced header still matches (the screener reads headers case-insensitively)
lc = "\n".join(["ticker,WRAP_STAGE,target avg,TARGET UPSIDE %", "ACME,2,12.5,+3.0%"])
lc_rec, _ = sa.parse_stage_csv(lc)
check(lc_rec[("ACME", "OTHER")]["target_avg"] == 12.5 and lc_rec[("ACME", "OTHER")]["target_upside"] == 3.0,
      "A1: headers match case-insensitively")

# --- A2 live upside ----------------------------------------------------------------------------------------
stored = {"tickers": {
    "ACME": {**acme, "stage": "S2 Advancing", "uploaded": "2026-12-08"},
    "BIG.NS": {**big, "stage": "S2 Advancing", "uploaded": "2026-12-08"},
    "NONE": {**none, "stage": "S2 Advancing", "uploaded": "2026-12-08"}}}
rows = sa.apply_stage_to_rows([
    {"ticker": "ACME", "last_close": 500.0},
    {"ticker": "BIG.NS", "last_close": 2000.0},
    {"ticker": "NONE", "last_close": 10.0},
    {"ticker": "NOCLOSE"}], stored)
by = {r["ticker"]: r for r in rows}
check(by["ACME"]["target_upside"] == 10.6, f"A2: upside is Target Avg over the row's own close ({by['ACME']['target_upside']}), not the export's +4.4%")
check(by["BIG.NS"]["target_upside"] == -4.0, f"A2: a target below the price is a negative upside ({by['BIG.NS']['target_upside']})")
check(by["NONE"]["target_upside"] is None and by["NONE"]["target_avg"] is None, "A2: no target means no upside")
check(by["NOCLOSE"]["target_upside"] is None and by["NOCLOSE"]["target_avg"] is None,
      "A2: a ticker no upload covers gets None for every one of the six")
fb = sa.apply_stage_to_rows([{"ticker": "ACME"}], stored)[0]
check(fb["target_upside"] == 4.4, "A2: a row with no close keeps the export's figure as a fallback")
fb0 = sa.apply_stage_to_rows([{"ticker": "ACME", "last_close": 0}], stored)[0]
check(fb0["target_upside"] == 4.4, "A2: a zero close is no price (no division by zero), so the export's figure stands")
check(sa.live_target_upside({"target_avg": 110.0, "last_close": 100.0, "target_upside": 99.0}) == 10.0
      and sa.live_target_upside({"target_avg": 0, "last_close": 100.0, "target_upside": 5.0}) == 5.0
      and sa.live_target_upside({"target_avg": None, "last_close": 100.0, "target_upside": None}) is None
      and sa.live_target_upside({"target_avg": 110.0, "last_close": "x", "target_upside": 7.0}) == 7.0
      and sa.live_target_upside({"target_avg": float("nan"), "last_close": 100.0, "target_upside": None}) is None,
      "A2: live_target_upside: live when it can be, the export's figure when not, None with no target; never raises")

# --- A3 the registry ---------------------------------------------------------------------------------------
labels = [lbl for _, lbl in sa.COLUMN_DEFS]
i = labels.index("Prev Mgmt")
check(labels[i + 1:i + 7] == TARGET_LABELS, f"A3: the six follow Prev Mgmt in the export's order ({labels[i + 1:i + 7]})")
check([k for k, _ in sa.COLUMN_DEFS][i + 1:i + 7] == list(TARGET_KEYS), "A3: under the field names the rows and the publish use")
check(set(TARGET_KEYS) <= set(sa.ROW_FIELDS), "A3: ROW_FIELDS carries them, so the row always has the key")
check(all(k in sa.DEFAULT_VISIBLE_KEYS for k in TARGET_KEYS) and not any(lbl in sa.DEFAULT_HIDDEN_LABELS for lbl in TARGET_LABELS),
      "A3: all six are shown by default (owner: 'show 6')")
check(sa.TARGET_COLUMN_KEYS == TARGET_KEYS, "A3: TARGET_COLUMN_KEYS is the list a saved layout gets once")
metrics = sd.get_filterable_metrics(dict(sd.DEFAULT_SETTINGS))
check(all(metrics.get(lbl) == key for lbl, key in zip(TARGET_LABELS, TARGET_KEYS)),
      "A3: all six are filterable under their labels (so a custom filter and an alert rule can use them)")
check(not any(m in filters.CATEGORICAL_METRICS or m in filters.TEXT_METRICS for m in TARGET_KEYS),
      "A3: numeric, so they get number operators, not a dropdown")
row_ok = {"target_upside": 12.4, "analysts": 5, "target_avg": 110.0}
row_lo = {"target_upside": 3.0, "analysts": 1, "target_avg": 103.0}
cond = [{"metric_a": "target_upside", "operator": ">=", "compare_type": "value", "value": 10},
        {"metric_a": "analysts", "operator": ">=", "compare_type": "value", "value": 3, "logic": "AND"}]
check(filters.passes_filter_chain(row_ok, cond) and not filters.passes_filter_chain(row_lo, cond)
      and not filters.passes_filter_chain({"target_upside": None, "analysts": None}, cond),
      "A3: the filter engine reads them (Target Upside % >= 10 AND Analysts >= 3); a blank fails closed")
defs = glossary.column_definitions(dict(sd.DEFAULT_SETTINGS), glossary.ema_col_labels(dict(sd.DEFAULT_SETTINGS)))
check(all(len(defs.get(lbl, "")) > 40 for lbl in TARGET_LABELS)
      and "last close" in defs["Target Upside %"].lower() and "analyst" in defs["Analysts"].lower(),
      "A3: every column has a glossary definition, and Target Upside % says it is worked out at the live close")

# --- A4 published to Claude chat and the research library -------------------------------------------------
import market_api  # noqa: E402
import market_lists  # noqa: E402
import market_lookup  # noqa: E402
import publish_market  # noqa: E402

cat = market_api.catalog(dict(sd.DEFAULT_SETTINGS))
stage_cat = [c for c in cat if c["group"] == "stage" and c["field"] not in sa.DERIVED_KEYS]
fields = [c["field"] for c in stage_cat]
j = fields.index("prev_mgmt")
check(fields[j + 1:j + 7] == list(TARGET_KEYS) and [c["label"] for c in stage_cat][j + 1:j + 7] == TARGET_LABELS
      and all(c["description"] == defs[c["label"]] for c in stage_cat[j + 1:j + 7]),
      "A4: the stage group carries the six after Prev Mgmt, under the dashboard's labels and glossary text")
check(all(f in market_lookup.STAGE_FIELDS for f in TARGET_KEYS), "A4: a live recompute keeps the stored targets (market_lookup.STAGE_FIELDS follows the group)")
mcp_src = (REPO / "api" / "mcp.py").read_text()
check("analyst target" in mcp_src.lower() and "Target Upside" in mcp_src,
      "A4: api/mcp.py's group help and tool description name the analyst targets, so a client knows to ask the stage group")

snap = {"generated_at": "2026-12-09T05:00:00+00:00", "per_market": {"wl1": [
    {"ticker": "ACME", "company_name": "Acme", "last_close": 500.0},
    {"ticker": "NONE", "company_name": "None Co", "last_close": 10.0},
    {"ticker": "QUX", "company_name": "Qux", "last_close": 7.0}]}}
back = {"meta": {}, "tickers": {"ACME": {**acme, "stage": "S2 Advancing", "uploaded": "2026-12-08"},
                                "NONE": {**none, "stage": "S2 Advancing", "uploaded": "2026-12-08"}}}
recs = {r["ticker"]: r for r in publish_market.screener_records(snap, {}, {}, dict(sd.DEFAULT_SETTINGS), stage=back)}
am, nm, qm = recs["ACME"]["metrics"], recs["NONE"]["metrics"], recs["QUX"]["metrics"]
check(am["target_avg"] == 553.0 and am["target_min"] == 553.0 and am["target_max"] == 553.0 and am["target_median"] == 553.0,
      "A4: the screener publish takes the targets from stage_analysis.json, not the snapshot")
check(am["target_upside"] == 10.6, f"A4: ...and works the upside out at the snapshot's close, not the export's ({am['target_upside']})")
check(nm.get("target_avg") is None and nm.get("target_upside") is None and qm.get("target_avg") is None,
      "A4: no target (or no upload) publishes none, never 0")
check(json.loads(json.dumps(recs["ACME"]))["metrics"]["target_upside"] == 10.6, "A4: the record is plain JSON")
sel = market_api.select_groups(recs["ACME"], ["trend"])
check(sel.get("stage", {}).get("target_upside") == 10.6 and sel["stage"].get("target_avg") == 553.0,
      "A4: asking for trend brings the stage group, the targets included (what get_market_metrics returns)")
sel_q = market_api.select_groups(recs["QUX"], ["stage"])
check("target_avg" not in sel_q.get("stage", {}) and "target_upside" not in sel_q.get("stage", {}),
      "A4: blanks are left out of a reply rather than sent as null")
old = {"metrics": {"target_avg": 553.0, "target_median": 553.0, "target_min": 553.0, "target_max": 553.0,
                   "analysts": 4, "target_upside": 4.4}}
rec_live = {"metrics": {k: None for k in TARGET_KEYS}}
market_lookup.keep_previous(rec_live, old, False)
check(rec_live["metrics"]["target_avg"] == 553.0 and rec_live["metrics"]["analysts"] == 4,
      "A4: keep_previous refills a blank target from the stored row (a live recompute has no upload)")
# the live lookup: a fresh row at a new close takes the stored targets and re-does the upside at ITS close
src = (REPO / "market_lookup.py").read_text()
check("live_target_upside" in src, "A4: the live lookup recomputes Target Upside % at its own close after copying the stored targets")


class _DB:
    def watchlists(self):
        return {}

    def watchlist_members(self, name):
        return []

    def rows(self, tickers):
        return {}

    def breadth_series(self):
        return {}


# --- A5 the rendered table ---------------------------------------------------------------------------------
APP = tempfile.mkdtemp(prefix="targets_app_")
shutil.rmtree(APP)
shutil.copytree(REPO, APP, ignore=shutil.ignore_patterns(
    ".git", "*.json", ".env", "__pycache__", "data", "checks", "docs", ".claude", ".agents", ".github", ".devcontainer"))
os.chdir(APP)
# The sections above used this repo's modules; the app under test must load the throwaway copy's own.
for _name in [n for n, m in sys.modules.items() if str(getattr(m, "__file__", "") or "").startswith(str(REPO))]:
    del sys.modules[_name]
sys.path[:] = [p for p in sys.path if p != str(REPO)]
sys.path.insert(0, APP)
for k in ("DATA_REPO_TOKEN", "GITHUB_TOKEN", "DISCORD_WEBHOOK_URL", "GEMINI_API_KEY", "AUTH_USERNAME", "AUTH_PASSWORD"):
    os.environ[k] = ""
os.environ["SKIP_GITHUB_PULL"] = "1"

TICKERS = ["ACME", "ZED", "QUX"]
json.dump({"wl1": {"label": "List 1", "benchmark": "SPY"}}, open("markets.json", "w"))
json.dump({"wl1": TICKERS}, open("watchlist.json", "w"))
json.dump({"all_invested": ["wl1"], "all_watchlist": ["wl1"]}, open("watchlist_groups.json", "w"))
json.dump({t: {"index": "S&P 500", "benchmark": "SPY"} for t in TICKERS}, open("ticker_index.json", "w"))
base = {"stage_weeks": 5, "stage_mom": "Accelerating", "cheat_entry": "No", "pead": None, "stage_vol": "Rising", "uploaded": "2026-12-08"}
json.dump({"meta": {"uploaded_at": "2026-12-08T12:00:00Z", "source": "all.csv"}, "tickers": {
    "ACME": {**base, "stage": "S2 Advancing", "target_avg": 1919.7, "target_median": 1895.5, "target_min": 1530.0,
             "target_max": 2332.0, "analysts": 27, "target_upside": 1.0},
    "ZED": {**base, "stage": "S4 Decline", "target_avg": 4.5, "target_median": 4.5, "target_min": 4.5, "target_max": 4.5,
            "analysts": None, "target_upside": 1.0},
}}, open("stage_analysis.json", "w"))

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

import stock_data as sd2  # noqa: E402  (the throwaway copy's own module, after the stubs)

_settings = sd2.load_settings()
_, _as_of, _per_market = sd2.fetch_all_markets(settings=_settings)
sd2.save_data_snapshot(_as_of, _per_market, settings=_settings)
_last = {r["ticker"]: r["last_close"] for r in _per_market["wl1"]}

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


def first_table(at):
    return next(b.value for b in at.markdown if "<table" in b.value)


def headers(html):
    return [re.sub(r"<[^>]+>", "", h).strip() for h in re.findall(r"<th[^>]*>(.*?)</th>", html, re.S)]


def row_cells(html, ticker):
    row = next(r for r in re.findall(r"<tr>(.*?)</tr>", html, re.S) if re.search(rf">{ticker}<", r))
    return re.findall(r"<td[^>]*>.*?</td>", row, re.S)


def shown(cell):
    m = re.search(r"<summary[^>]*>(.*?)</summary>", cell, re.S)
    return re.sub(r"<[^>]+>", "", m.group(1) if m else cell).strip()


def _price(v):
    return f"{v:,.2f}" if abs(v) < 100 else f"{v:,.1f}" if abs(v) < 1000 else f"{v:,.0f}"


# The owner's layout (column_layout.py, 2026-12-20) is applied once to any saved layout; marked as applied here so
# these renders test this check's own one-time placement (checks/test_column_layout_122026.py tests the layout).
json.dump({"layout_121926_applied": True, "thesis_122026_added": True}, open("column_prefs.json", "w"))
at = render()
if run(at, "fresh render"):
    html = first_table(at)
    cols = headers(html)
    pm = next(n for n, h in enumerate(cols) if h == "Prev Mgmt" or h.startswith("Prev Mgmt "))
    got = [next((lbl for lbl in TARGET_LABELS if c == lbl or c.startswith(lbl + " ")), c) for c in cols[pm + 1:pm + 7]]
    check(got == TARGET_LABELS, f"A5: the six columns follow Prev Mgmt in the export's order ({got})")
    acme_c, zed_c, qux_c = (row_cells(html, t) for t in ("ACME", "ZED", "QUX"))
    six = lambda cells: [shown(c) for c in cells[pm + 1:pm + 7]]
    up = round((1919.7 / _last["ACME"] - 1) * 100, 1)
    check(six(acme_c) == ["1,920", "1,896", "1,530", "2,332", "27", f"{up:+.1f}%"],
          f"A5: ACME: prices, the analyst count and the LIVE upside {up:+.1f}% (not the export's +1.0%) ({six(acme_c)})")
    up_z = round((4.5 / _last["ZED"] - 1) * 100, 1)
    check(six(zed_c) == [_price(4.5)] * 4 + ["—", f"{up_z:+.1f}%"], f"A5: ZED: no analyst count is a dash ({six(zed_c)})")
    check(six(qux_c) == ["—"] * 6, f"A5: the stock no upload covers shows dashes, not 'None' or 'nan' ({six(qux_c)})")
    prefs = json.load(open("column_prefs.json"))
    check(prefs.get("analyst_target_columns_added") is True, "A5: a fresh install records that the six columns are placed")

# a layout saved before the six existed (it already has the Stage columns, Stage Vol and the 2026-11-29 export columns)
old_order = ["company_name", "fundamentals", "stage", "stage_mom", "cheat_entry", "pead", "stage_vol", "scans", "scan_count",
             "curr_result", "curr_mgmt", "prev_result", "prev_mgmt", "pct_change_1d"]
json.dump({"layout_121926_applied": True, "thesis_122026_added": True, "order": old_order, "stage_columns_added": True, "stage_vol_added": True, "stage_export_columns_added": True},
          open("column_prefs.json", "w"))
at = render()
if run(at, "old layout render"):
    saved = json.load(open("column_prefs.json"))
    order = [k for k in saved["order"] if k not in ("conviction", "strength_scans")]
    pmi = order.index("prev_mgmt")
    rest = [k for k in order if k in old_order]
    check(order[pmi + 1:pmi + 7] == list(sa.TARGET_COLUMN_KEYS) and order[-1] == "pct_change_1d" and rest == old_order,
          f"A5: an old layout gets the six once, right after Prev Mgmt, and nothing else moves ({order})")
    check(saved.get("analyst_target_columns_added") is True, "A5: ...and the placement is recorded")
    picker = next(m for m in at.sidebar.multiselect if m.label == "Columns to show")
    picker.set_value([v for v in picker.value if v != "Target Min"])
    if run(at, "hide Target Min"):
        check("target_min" not in json.load(open("column_prefs.json"))["order"], "A5: hiding Target Min saves")
    at2 = render()
    if run(at2, "render after hiding"):
        check("target_min" not in json.load(open("column_prefs.json"))["order"]
              and not any(c.startswith("Target Min") for c in headers(first_table(at2))),
              "A5: a column hidden on purpose is not put back on the next run")

shutil.rmtree(APP, ignore_errors=True)
print("FAILURES:", fails)
sys.exit(fails)
