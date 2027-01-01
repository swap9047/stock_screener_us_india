"""The six Stage export columns after Stage Vol (owner, 2026-11-29): Scans, Scan Count, Curr Result,
Curr Mgmt, Prev Result, Prev Mgmt.

The Stage Analysis CSV gained Scans, Scan Count, Curr Mgmt Sentiment, Curr Results, Prev Mgmt Sentiment and
Prev Results. They are parsed with the rest of the upload, stored per ticker, shown right after Stage Vol and
colour-coded. Fixtures use the real export's cell shapes with invented tickers.

  X1  parsing: a scan list and its count, a US row with neither, a count of 0 with no scans, blank sentiment
      cells, "pending" read case-insensitively, a word outside the list reported (not stored), an older export
      without the columns, duplicate scan names, a count that is not a number
  X2  storing: merge_upload / apply_stage_to_rows carry the six fields (None for a ticker no upload covers),
      and the JSON file round-trips a list
  X3  the registry: the six sit right after Stage Vol, visible by default, Scans display-only, the other five
      filterable (four dropdowns best-first, Scan Count numeric); the filter engine and an alert condition read
      them; sorting Scans sorts by the count
  X4  colours: every word of both lists has one, best green to worst red; Scan Count bands grey / amber /
      green / dark green
  X6  published (owner, 2026-11-29: "publish to claude chat as well"): the stage group carries the six, the
      screener publish takes them from the upload, get_market_metrics / get_watchlist return them, a live
      recompute keeps the stored ones
  X5  the rendered table: the columns follow Stage Vol in the asked order, Scans shows two names and "+N" with
      the whole list on hover, dashes for a ticker with no data, colours on the cells; a layout saved before
      them gets them once and a column hidden afterwards stays hidden

Offline: no data files, no network (the render uses a throwaway copy of the repo and a synthetic snapshot).
"""

import ast
import json
import os
import re
import shutil
import sys
import tempfile
import zlib
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import filters  # noqa: E402
import glossary  # noqa: E402
import stage_analysis as sa  # noqa: E402
import stock_data as sd  # noqa: E402

fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


# --- X1 parsing --------------------------------------------------------------------------------------------
# Since 2026-12-19 the columns come from the TradingView + TheWrap export (stockscans_scans /
# stockscans_scan_count; the sentiment and results headers unchanged): checks/wrap_export_fixture.py.
sys.path.insert(0, str(REPO / "checks"))
from wrap_export_fixture import HEADER as WRAP_HEADER, export_csv, row as wrow  # noqa: E402


def line(ticker, exchange, scans, count, cm, cr, pm, pr):
    return wrow(ticker, exchange, cells={"Curr Mgmt Sentiment": cm, "Curr Results": cr, "Prev Mgmt Sentiment": pm,
                                         "Prev Results": pr}, stockscans_scans=scans, stockscans_scan_count=count)


CSV = export_csv([
    line("ACME", "NSE", "Scan A, Scan B, Scan C, Scan D", "4", "Bullish", "Excellent", "Optimistic", "Strong"),
    line("ZED", "NSE", "", "0", "Cautious", "Weak", "Neutral", "pending"),
    line("USCO", "NASDAQ", "", "", "Bullish", "Average", "Optimistic", "Strong"),
    line("BLANK", "NSE", "Scan A", "1", "", "", "", ""),
    line("ODD", "NSE", "Scan A, Scan A, Scan B", "x", "Euphoric", "STRONG", "Poor", "Neutral"),
])
records, report = sa.parse_stage_csv(CSV)
acme, zed, us, blank, odd = (records[("ACME", "NSE")], records[("ZED", "NSE")], records[("USCO", "OTHER")],
                             records[("BLANK", "NSE")], records[("ODD", "NSE")])
check(acme["scans"] == ["Scan A", "Scan B", "Scan C", "Scan D"] and acme["scan_count"] == 4
      and (acme["curr_mgmt"], acme["curr_result"], acme["prev_mgmt"], acme["prev_result"]) == ("Bullish", "Excellent", "Optimistic", "Strong"),
      f"X1: a full row keeps its scans in order, their count and the four words ({acme})")
check(zed["scans"] is None and zed["scan_count"] == 0 and zed["prev_result"] == "Pending",
      f"X1: a count of 0 with no scans is 0 (scanned, passed none), and 'pending' reads as Pending ({zed})")
check(us["scans"] is None and us["scan_count"] is None and us["curr_mgmt"] == "Bullish",
      "X1: a US row has no scans and no count (None, not 0), yet keeps its sentiment and results")
check(all(blank[k] is None for k in ("curr_mgmt", "curr_result", "prev_mgmt", "prev_result")) and blank["scan_count"] == 1
      and "curr mgmt sentiment" not in sa.parse_stage_csv(export_csv([line("BLANK", "NSE", "Scan A", "1", "", "", "", "")]))[1]["bad_values"],
      "X1: blank sentiment / results cells are None and are not reported as bad values")
check(odd["curr_mgmt"] == "Euphoric" and odd["curr_result"] == "Strong" and odd["prev_mgmt"] == "Poor" and odd["prev_result"] == "Neutral"
      and report["bad_values"].get("curr mgmt sentiment") == ["Euphoric"],
      f"X1: a word outside the list is kept as typed and named in the preview, 'STRONG' is read case-insensitively ({report['bad_values']})")
check(odd["scans"] == ["Scan A", "Scan B"] and odd["scan_count"] == 2,
      "X1: duplicate scan names are dropped, and a count that is not a number falls back to the list's length")
lean = [h for h in WRAP_HEADER if h.lower() not in ("stockscans_scans", "stockscans_scan_count", "curr mgmt sentiment",
                                                     "curr results", "prev mgmt sentiment", "prev results")]
old_rec, old_rep = sa.parse_stage_csv(export_csv([wrow("ACME", "NASDAQ")], header=lean))
a = old_rec[("ACME", "OTHER")]
check(all(a[k] is None for k in sa.EXPORT_COLUMN_KEYS) and old_rep["bad_values"] == {} and a["stage"] == "S2 Advancing",
      "X1: an export without these columns still parses, the six fields empty and nothing reported")
check(sa.parse_word(" excellent ", sa.RESULT_VALUES) == "Excellent" and sa.parse_word("", sa.RESULT_VALUES) is None
      and sa.parse_scans(" a , ,b,a ") == ["a", "b"] and sa.parse_scans(None) == [],
      "X1: parse_word / parse_scans trim, ignore case and blanks")

# --- X2 storing --------------------------------------------------------------------------------------------
matched, unmatched, missing = sa.match_to_universe(records, ["ACME.NS", "ZED.NS", "USCO", "BLANK.NS", "ODD.NS", "QUX"])
check(matched["ACME.NS"]["scans"] == acme["scans"] and "QUX" in missing, "X2: the six fields survive matching to the watchlists' tickers")
stored = sa.merge_upload({}, matched, "all.csv", now=datetime(2026, 11, 29, tzinfo=timezone.utc))
tmp = tempfile.mkdtemp()
path = os.path.join(tmp, "stage_analysis.json")
sa.STAGE_ANALYSIS_FILE = path
sa.save_stage_analysis(stored)
back = sa.load_stage_analysis()
check(back["tickers"]["ACME.NS"]["scans"] == acme["scans"] and back["tickers"]["ZED.NS"]["scan_count"] == 0
      and back["tickers"]["USCO"]["scan_count"] is None, "X2: a list and a 0 survive the JSON file")
rows = [{"ticker": "ACME.NS"}, {"ticker": "QUX"}]
sa.apply_stage_to_rows(rows, back)
check(rows[0]["scan_count"] == 4 and rows[0]["curr_mgmt"] == "Bullish"
      and all(rows[1][k] is None for k in sa.EXPORT_COLUMN_KEYS),
      "X2: rows get the fields, and a ticker no upload covers gets None for each (never a missing key)")
shutil.rmtree(tmp, ignore_errors=True)
sa.STAGE_ANALYSIS_FILE = "stage_analysis.json"

# --- X3 registry -------------------------------------------------------------------------------------------
# Strength Scans (2026-11-29) sits right after Scan Count but is not an export column -- it is derived from the
# owner's scan groups (checks/test_conviction_112926.py covers it) -- so the export's six are checked without it.
keys = [k for k, _l in sa.COLUMN_DEFS if k not in sa.DERIVED_KEYS]
labels = [lbl for k, lbl in sa.COLUMN_DEFS if k not in sa.DERIVED_KEYS]
i = keys.index("stage_vol")
check(keys[i + 1:i + 7] == ["scans", "scan_count", "curr_result", "curr_mgmt", "prev_result", "prev_mgmt"]
      and labels[i + 1:i + 7] == ["Scans", "Scan Count", "Curr Result", "Curr Mgmt", "Prev Result", "Prev Mgmt"]
      and all(k in sa.DEFAULT_VISIBLE_KEYS for k in sa.EXPORT_COLUMN_KEYS),
      "X3: Scans, Scan Count, Curr Result, Curr Mgmt, Prev Result, Prev Mgmt follow Stage Vol and show by default")
metrics = sd.get_filterable_metrics(dict(sd.DEFAULT_SETTINGS))
check("Scans" not in metrics and all(metrics.get(lbl) == k for k, lbl in sa.COLUMN_DEFS if k not in sa.DISPLAY_ONLY_KEYS)
      and sa.DISPLAY_ONLY_KEYS == ("scans", "wrap_scans", "wrap_extra_scans", "wrap_warnings"),
      "X3: every new column but the name lists (Scans, Wrap Scans, Extra Scans, Warnings) is filterable; the lists are display-only")
check(filters.CATEGORICAL_METRICS["curr_mgmt"] == ["Bullish", "Optimistic", "Neutral", "Cautious", "Bearish", "Poor"]
      and filters.CATEGORICAL_METRICS["prev_mgmt"] == filters.CATEGORICAL_METRICS["curr_mgmt"]
      and filters.CATEGORICAL_METRICS["curr_result"] == ["Excellent", "Strong", "Average", "Neutral", "Weak", "Poor", "Pending"]
      and filters.CATEGORICAL_METRICS["prev_result"] == filters.CATEGORICAL_METRICS["curr_result"]
      and "scan_count" not in filters.CATEGORICAL_METRICS and "scans" not in filters.CATEGORICAL_METRICS,
      "X3: the four words are dropdowns declared best-first (Poor / Pending last); Scan Count stays numeric")
row = {"ticker": "ACME.NS", **{k: acme[k] for k in sa.EXPORT_COLUMN_KEYS}}
check(filters.passes_filter(row, {"metric_a": "curr_mgmt", "operator": "in", "compare_type": "value", "value": ["Bullish", "Optimistic"]})
      and not filters.passes_filter(row, {"metric_a": "curr_result", "operator": "in", "compare_type": "value", "value": ["Weak", "Poor"]})
      and filters.passes_filter(row, {"metric_a": "scan_count", "operator": ">=", "compare_type": "value", "value": 3})
      and not filters.passes_filter(row, {"metric_a": "scan_count", "operator": ">", "compare_type": "value", "value": 4}),
      "X3: the filter engine (and so alert rules) reads the dropdowns and the count")
nodata = {"ticker": "QUX", **{k: None for k in sa.EXPORT_COLUMN_KEYS}}
check(not filters.passes_filter(nodata, {"metric_a": "scan_count", "operator": ">=", "compare_type": "value", "value": 0})
      and not filters.passes_filter(nodata, {"metric_a": "curr_mgmt", "operator": "in", "compare_type": "value", "value": ["Bullish"]}),
      "X3: a ticker with no data fails these filters closed -- a missing count is not 0")

APP_SRC = (REPO / "app.py").read_text()
tree = ast.parse(APP_SRC)


def grab(names):
    """Exec the named module-level assignments / functions of app.py into a namespace (app.py is a script)."""
    import html as _html
    import pandas as _pd
    from conviction import normalize_groups, grouped_scans
    ns = {"html": _html, "pd": _pd, "st": None, "normalize_scan_groups": normalize_groups, "grouped_scans": grouped_scans}
    for n in tree.body:
        nm = n.name if isinstance(n, ast.FunctionDef) else next(
            (t.id for t in getattr(n, "targets", []) if isinstance(t, ast.Name)), None)
        if nm in names:
            exec(compile(ast.Module([n], []), "app", "exec"), ns)
    return ns


ns = grab({"MGMT_COLORS", "RESULT_COLORS", "SCAN_COUNT_BANDS", "scan_count_style", "scans_cell", "with_tooltip", "_sort_label_to_field"})
check(ns["_sort_label_to_field"]("Scans", {"Scans": "scans"}) == "scan_count" and ns["_sort_label_to_field"]("Curr Mgmt", {"Curr Mgmt": "curr_mgmt"}) == "curr_mgmt",
      "X3: sorting Scans sorts by Scan Count; the other columns sort by their own field")

# --- X4 colours --------------------------------------------------------------------------------------------
M, R = ns["MGMT_COLORS"], ns["RESULT_COLORS"]
check(set(M) == set(sa.MGMT_VALUES) and set(R) == set(sa.RESULT_VALUES),
      "X4: every word either list can hold has a colour, and no colour is for a word that cannot occur")
check(M["Bullish"] == "#1e8449" and M["Optimistic"] == "#138d75" and M["Neutral"] == "#9a7d0a" and M["Cautious"] == "#d35400"
      and M["Bearish"] == "#c0392b" and M["Poor"] == "#c0392b"
      and R["Excellent"] == "#1e8449" and R["Strong"] == "#138d75" and R["Average"] == "#9a7d0a" and R["Weak"] == "#d35400"
      and R["Poor"] == "#c0392b" and R["Pending"] == "#7f8c8d",
      "X4: green for the top two, amber in the middle, orange then red below it (the Stage columns' palette); Pending grey")
st = ns["scan_count_style"]
check("#7f8c8d" in st(0) and "#9a7d0a" in st(1) and "#9a7d0a" in st(2) and "#138d75" in st(3) and "#138d75" in st(5)
      and "#1e8449" in st(6) and "#1e8449" in st(12) and "700" in st(6) and st(None) == "" and st(float("nan")) == "" and st("x") == "",
      "X4: Scan Count: 0 grey, 1-2 amber, 3-5 green, 6+ dark green and bold; blank or NaN uncoloured")
cell = ns["scans_cell"]({"scans": ["A", "B", "C", "D"]})
check("A, B +2" in cell and "4 scan(s) passed" in cell and "• D" in cell and ns["scans_cell"]({"scans": ["A", "B"]}).count("+") == 0
      and ns["scans_cell"]({"scans": None}) == "—" and ns["scans_cell"]({}) == "—",
      "X4: Scans shows two names and '+N' with every name in the hover; fewer than three show no '+'; none is a dash")
check(all(len(glossary.column_definitions(dict(sd.DEFAULT_SETTINGS), glossary.ema_col_labels(dict(sd.DEFAULT_SETTINGS))).get(lbl, "")) > 20 for lbl in labels[i + 1:i + 7]),
      "X4: every new column has a glossary definition")

# --- X6 published to Claude chat and the research library (owner, 2026-11-29) ------------------------------
import market_api  # noqa: E402
import market_lists  # noqa: E402
import market_lookup  # noqa: E402
import publish_market  # noqa: E402

cat = market_api.catalog(dict(sd.DEFAULT_SETTINGS))
stage_cat = [c for c in cat if c["group"] == "stage" and c["field"] not in sa.DERIVED_KEYS]
at = [c["field"] for c in stage_cat].index("stage_vol") + 1
check([c["field"] for c in stage_cat][at:at + 6] == list(sa.EXPORT_COLUMN_KEYS)
      and [c["label"] for c in stage_cat][at:at + 6] == ["Scans", "Scan Count", "Curr Result", "Curr Mgmt", "Prev Result", "Prev Mgmt"]
      and all(c["description"] == glossary.column_definitions(dict(sd.DEFAULT_SETTINGS), glossary.ema_col_labels(dict(sd.DEFAULT_SETTINGS)))[c["label"]]
              for c in stage_cat[at:at + 6]),
      "X6: the stage group carries the six, after Stage Vol, under the dashboard's labels and glossary text")
check(tuple(f for f in market_lookup.STAGE_FIELDS if f not in sa.DERIVED_KEYS)[at:at + 6] == sa.EXPORT_COLUMN_KEYS,
      "X6: a live recompute keeps the stored six (market_lookup.STAGE_FIELDS follows the group)")
snap = {"generated_at": "2026-11-29T05:00:00+00:00", "per_market": {"wl1": [
    {"ticker": "ACME.NS", "company_name": "Acme", "last_close": 10.0, "scans": None, "curr_mgmt": None},
    {"ticker": "ZED.NS", "company_name": "Zed", "last_close": 5.0},
    {"ticker": "QUX", "company_name": "Qux", "last_close": 7.0}]}}
recs = {r["ticker"]: r for r in publish_market.screener_records(snap, {}, {}, dict(sd.DEFAULT_SETTINGS), stage=back)}
am, zm, qm = recs["ACME.NS"]["metrics"], recs["ZED.NS"]["metrics"], recs["QUX"]["metrics"]
check(am["scans"] == acme["scans"] and am["scan_count"] == 4 and am["curr_mgmt"] == "Bullish" and am["prev_result"] == "Strong",
      "X6: the screener publish takes the six from stage_analysis.json, not the snapshot (whose copy may be a week behind)")
check(zm["scan_count"] == 0 and zm.get("scans") is None and qm.get("scan_count") is None,
      "X6: a count of 0 is published as 0; a ticker the upload lacks publishes none (never 0)")
check(json.loads(json.dumps(recs["ACME.NS"]))["metrics"]["scans"] == acme["scans"], "X6: the record (a list included) is plain JSON")
sel = market_api.select_groups(recs["ACME.NS"], ["trend"])
check(sel.get("stage", {}).get("scan_count") == 4 and sel["stage"].get("curr_result") == "Excellent",
      "X6: asking for trend brings the stage group, the six included (what get_market_metrics returns)")
sel_q = market_api.select_groups(recs["QUX"], ["stage"])
check("scan_count" not in sel_q.get("stage", {}) and "scans" not in sel_q.get("stage", {}),
      "X6: blanks are left out of a reply rather than sent as null")
old = {"metrics": {"scans": ["Scan A"], "scan_count": 1, "curr_mgmt": "Neutral"}}
rec_live = {"metrics": {"scans": None, "scan_count": None, "curr_mgmt": None}}
market_lookup.keep_previous(rec_live, old, False)
check(rec_live["metrics"]["scans"] == ["Scan A"] and rec_live["metrics"]["scan_count"] == 1 and rec_live["metrics"]["curr_mgmt"] == "Neutral",
      "X6: a live recompute (which has no upload) keeps the stored values instead of blanking them")


class _DB:
    def watchlists(self):
        return [{"name": "wl1", "label": "List 1", "kind": "watchlist", "benchmark": "SPY"}]

    def watchlist_members(self, name):
        return ["ACME.NS", "QUX", "ZED.NS"]

    def rows(self, tickers):
        return {t: recs[t] for t in tickers if t in recs}

    def breadth_series(self):
        return []


tbl = market_lists.watchlist_table(_DB(), "List 1", groups=["stage"], sort_by="Scan Count", settings=dict(sd.DEFAULT_SETTINGS))
check(tbl["found"] and [r["ticker"] for r in tbl["rows"]] == ["ACME.NS", "ZED.NS", "QUX"]
      and tbl["rows"][0]["Scans"] == acme["scans"] and tbl["rows"][0]["Curr Mgmt"] == "Bullish"
      and "Scan Count" in tbl["definitions"],
      f"X6: get_watchlist shows the six by label and sorts by Scan Count, a stock without one last ({[r['ticker'] for r in tbl['rows']]})")
tbl2 = market_lists.watchlist_table(_DB(), "List 1", groups=["stage"], sort_by="Scans", settings=dict(sd.DEFAULT_SETTINGS))
check(tbl2["found"] and len(tbl2["rows"]) == 3, "X6: sorting by Scans (a list) does not raise")

# --- X5 the rendered table ---------------------------------------------------------------------------------
APP = tempfile.mkdtemp(prefix="stage_export_")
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
base = {"stage_weeks": 5, "stage_mom": "Accelerating", "cheat_entry": "No", "pead": None, "stage_vol": "Rising", "uploaded": "2026-11-29"}
json.dump({"meta": {"uploaded_at": "2026-11-29T12:00:00Z", "source": "all.csv"}, "tickers": {
    "ACME": {**base, "stage": "S2 Advancing", "scans": ["Scan A", "Scan B", "Scan C", "Scan D"],
             "scan_count": 4, "curr_result": "Excellent", "curr_mgmt": "Bullish", "prev_result": "Strong", "prev_mgmt": "Optimistic"},
    "ZED": {**base, "stage": "S4 Decline", "scans": None, "scan_count": 0, "curr_result": "Poor", "curr_mgmt": "Bearish",
            "prev_result": "Pending", "prev_mgmt": "Cautious"},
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


# The owner's layout (column_layout.py, 2026-12-20) is applied once to any saved layout; marked as applied here so
# these renders test this check's own one-time placement (checks/test_column_layout_122026.py tests the layout).
json.dump({"layout_121926_applied": True, "thesis_122026_added": True}, open("column_prefs.json", "w"))
at = render()
if run(at, "fresh render"):
    html = first_table(at)
    cols = headers(html)
    # Strength Scans (derived, its own suite) sits after Scan Count: set it aside so the export's six are checked.
    _ss = next((n for n, h in enumerate(cols) if h.startswith("Strength Scans")), None)
    _drop = (lambda xs: xs[:_ss] + xs[_ss + 1:]) if _ss is not None else (lambda xs: xs)
    cols = _drop(cols)
    idx = lambda label: next(n for n, h in enumerate(cols) if h == label or h.startswith(label + " "))
    sv = idx("Stage Vol")
    follow = [re.sub(r"\s+.*$", "", c) if c.startswith(("Scans", "Scan Count")) else c for c in cols[sv + 1:sv + 7]]
    got = [next((lbl for lbl in ("Scan Count", "Scans", "Curr Result", "Curr Mgmt", "Prev Result", "Prev Mgmt") if c.startswith(lbl)), c)
           for c in cols[sv + 1:sv + 7]]
    check(got == ["Scans", "Scan Count", "Curr Result", "Curr Mgmt", "Prev Result", "Prev Mgmt"],
          f"X5: the six columns follow Stage Vol in the asked order ({got})")
    acme_c, zed_c, qux_c = (_drop(row_cells(html, t)) for t in ("ACME", "ZED", "QUX"))
    six = lambda cells: [shown(c) for c in cells[sv + 1:sv + 7]]
    check(six(acme_c) == ["Scan A, Scan B +2", "4", "Excellent", "Bullish", "Strong", "Optimistic"],
          f"X5: ACME's cells ({six(acme_c)})")
    check(six(zed_c) == ["—", "0", "Poor", "Bearish", "Pending", "Cautious"], f"X5: ZED: no scans is a dash, a count of 0 shows 0 ({six(zed_c)})")
    check(six(qux_c) == ["—"] * 6 or six(qux_c)[2:] == ["—"] * 4 and six(qux_c)[0] == "—",
          f"X5: the ticker no upload covers shows dashes, not 'None' or 'nan' ({six(qux_c)})")
    hover = acme_c[sv + 1].replace("&#10;", "\n")
    check("4 scan(s) passed" in hover and "Scan C" in hover and "Scan D" in hover,
          "X5: the Scans hover lists every scan")

    # The Styler writes a cell's colour as a CSS rule on its id, and the td carries that id. Parse the rules once.
    css = {}
    for sel, body in re.findall(r"([#\w,\s]+)\{([^}]*)\}", html.split("</style>")[0]):
        m = re.search(r"(?<![-\w])color:\s*(#[0-9a-fA-F]{6})", body)
        if m:
            for one in sel.split(","):
                css[one.strip().lstrip("#")] = m.group(1).lower()

    def color_of(cell):
        return css.get(re.search(r'id="(T_\w+_row\d+_col\d+)"', cell).group(1))

    # Scan Count is plain since 2026-11-29 (the colour bands moved to Strength Scans, checked in its own suite).
    check([color_of(c) for c in acme_c[sv + 3:sv + 7]] == ["#1e8449", "#1e8449", "#138d75", "#138d75"]
          and color_of(acme_c[sv + 2]) is None,
          f"X5: ACME: Excellent / Bullish dark green, Strong / Optimistic green; Scan Count plain ({[color_of(c) for c in acme_c[sv + 2:sv + 7]]})")
    check([color_of(c) for c in zed_c[sv + 3:sv + 7]] == ["#c0392b", "#c0392b", "#7f8c8d", "#d35400"]
          and color_of(zed_c[sv + 2]) is None,
          f"X5: ZED: Poor / Bearish red, Pending grey, Cautious orange; Scan Count plain ({[color_of(c) for c in zed_c[sv + 2:sv + 7]]})")
    check(all(color_of(c) is None for c in qux_c[sv + 1:sv + 7]), "X5: dashes are not coloured")
    prefs = json.load(open("column_prefs.json"))
    check(prefs.get("stage_export_columns_added") is True, "X5: a fresh install records that the six columns are placed")

# a layout saved before the six columns existed (it already has the Stage columns and Stage Vol)
old_order = ["company_name", "fundamentals", "stage", "stage_mom", "cheat_entry", "pead", "stage_vol", "pct_change_1d"]
json.dump({"layout_121926_applied": True, "thesis_122026_added": True, "order": old_order, "stage_columns_added": True, "stage_vol_added": True}, open("column_prefs.json", "w"))
at = render()
if run(at, "old layout render"):
    saved = json.load(open("column_prefs.json"))
    # Conviction and Strength Scans (2026-11-29) are placed by their own migrations; set them aside.
    order = [k for k in saved["order"] if k not in ("conviction", "strength_scans")]
    sv = order.index("stage_vol")
    rest = [k for k in order if k in old_order]
    check(order[sv + 1:sv + 7] == list(sa.EXPORT_COLUMN_KEYS) and order[-1] == "pct_change_1d" and rest == old_order,
          f"X5: an old layout gets the six once, right after Stage Vol, and nothing else moves ({order})")
    check(saved.get("stage_export_columns_added") is True, "X5: ...and the placement is recorded")
    picker = next(m for m in at.sidebar.multiselect if m.label == "Columns to show")
    picker.set_value([v for v in picker.value if v != "Prev Mgmt"])
    if run(at, "hide Prev Mgmt"):
        check("prev_mgmt" not in json.load(open("column_prefs.json"))["order"], "X5: hiding Prev Mgmt saves")
    at2 = render()
    if run(at2, "render after hiding"):
        check("prev_mgmt" not in json.load(open("column_prefs.json"))["order"]
              and not any(c.startswith("Prev Mgmt") for c in headers(first_table(at2))),
              "X5: a column hidden on purpose is not put back on the next run")

shutil.rmtree(APP, ignore_errors=True)
print("FAILURES:", fails)
sys.exit(fails)
