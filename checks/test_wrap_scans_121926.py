"""The owner's Wrap scans in the Stage Analysis upload (owner, 2026-12-19): one tick column per scan, Wrap Match
Count and wrap_combined_scans, imported, shown and filterable -- each scan as its own Yes / No filter, and the count.

The export gained the owner's own scans: a column per scan holding a tick where the stock matched it, "Wrap Match
Count" (how many) and "wrap_combined_scans" (the same names as one comma list). No scan name is in the code (public
repo): a scan column is any unknown header whose cells are only ticks or blank. Fixtures use invented names.

  W1  parsing: the tick columns found (a known column such as CE or Bal never taken, an all-blank scan between two
      ticked ones kept), the combined list read first with the ticks filling in, spelt as the headers, the count
      (and its fallback), a row that matched none ([] and 0), an export without the columns (None, None), a list
      that disagrees with the ticks counted for the preview, a list-only export
  W2  stored: merge_upload keeps the names in the meta (an upload without them keeps the old list),
      wrap_scan_names unions the meta with the tickers' names, apply_stage_to_rows attaches both fields
  W3  the engine: {"type": "wrap_scan"} Yes / No, case and spacing ignored, no Wrap data fails both, malformed fails;
      inside an OR group; described; its metric is wrap_scans; current-format for a saved rule; Discord cell
  W4  the Filters panel: one "Wrap scan: <name>" entry per scan right after Wrap Match Count, Yes / No specs, the
      count as a number filter, a saved scan selects exactly what the panel does
  W5  the registry and publishing: two columns after Target Upside %, hidden by default, Wrap Match Count filterable and
      numeric, Wrap Scans display-only, glossary text, the stage group / STAGE_FIELDS / api/mcp text carry them,
      the screener publish takes them from stage_analysis.json
  W6  the rendered table: hidden on a fresh or older layout; once placed, the list cell and the count, dashes for
      a stock with no Wrap data; the Filters menu offers each scan; a Wrap filter narrows the table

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

import alerts  # noqa: E402
import filters  # noqa: E402
import glossary  # noqa: E402
import quick_filters as qf  # noqa: E402
import stage_analysis as sa  # noqa: E402
import stock_data as sd  # noqa: E402

fails = 0
T = "\u2713"


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


# --- W1 parsing --------------------------------------------------------------------------------------------
# Since 2026-12-19 the scans come with the TradingView + TheWrap export (checks/wrap_export_fixture.py); here its
# own invented scans are taken out and each case appends the tick / count / list columns it is about.
sys.path.insert(0, str(REPO / "checks"))
import wrap_export_fixture as wx  # noqa: E402

BASE_HEADER = [h for h in wx.HEADER if h not in wx.SCANS and h not in ("Wrap Match Count", "wrap_combined_scans")]
SCANS = ["Scan Alpha (early)", "Scan Beta", "Scan Gamma", "Scan Delta + more"]


def base(ticker, exchange="NSE", ce="No"):
    return wx.row(ticker, exchange, wrap_cheat=ce, wrap_days_flagged="", wrap_pead_drift="")


def csv_text(header_extra, rows):
    """`rows` are (base row, [cells of header_extra])."""
    return wx.export_csv([{**r, **dict(zip(header_extra, cells))} for r, cells in rows],
                         header=BASE_HEADER + list(header_extra))


# Scan Gamma: nobody matched it this week, but it sits between two ticked columns.
extra = SCANS + ["Wrap Match Count", "wrap_combined_scans"]
rows = [
    (base("ACME"), [T, "", "", T, "2", "Scan Alpha (early), Scan Delta + more"]),
    (base("ZED", "BSE"), ["", T, "", "", "1", "scan beta"]),          # list spelt differently: canonical spelling kept
    (base("QUX", "NASDAQ"), ["", "", "", "", "0", ""]),               # checked, matched none
    (base("ODD"), ["", T, "", "", "", "Scan Alpha (early)"]),         # list and ticks disagree; no count
]
recs, rep = sa.parse_stage_csv(csv_text(extra, rows))
check(rep["wrap_scan_names"] == SCANS, f"W1: the four tick columns are the scans, in file order, the all-blank one between ticked ones included ({rep['wrap_scan_names']})")
acme, zed, qux, odd = recs[("ACME", "NSE")], recs[("ZED", "BSE")], recs[("QUX", "OTHER")], recs[("ODD", "NSE")]
check(acme["wrap_scans"] == ["Scan Alpha (early)", "Scan Delta + more"] and acme["wrap_match_count"] == 2,
      f"W1: the combined list and the count ({acme['wrap_scans']}, {acme['wrap_match_count']})")
check(zed["wrap_scans"] == ["Scan Beta"] and zed["wrap_match_count"] == 1,
      f"W1: a listed name is spelt as its column header ({zed['wrap_scans']})")
check(qux["wrap_scans"] == [] and qux["wrap_match_count"] == 0, "W1: a row that matched none is [] and 0, not blank")
check(odd["wrap_scans"] == ["Scan Alpha (early)", "Scan Beta"] and odd["wrap_match_count"] == 2,
      f"W1: a disagreeing row keeps every name from either, the blank count falls back to how many ({odd['wrap_scans']})")
check(rep["wrap_mismatch"] == 1 and rep["bad_stage"] == 0 and not rep["bad_values"],
      f"W1: the disagreement is counted for the preview, nothing else is reported ({rep['wrap_mismatch']}, {rep['bad_values']})")
check("wrap_cheat" not in rep["wrap_scan_names"] and "wrap_days_flagged" not in rep["wrap_scan_names"]
      and "wrap_pead_drift" not in rep["wrap_scan_names"],
      "W1: a known column (wrap_cheat's Yes/No, an all-blank known column) is never taken for a scan")
check(acme["target_avg"] is None and acme["stage"] == "S2 Advancing", "W1: the other columns still parse")

# an export without the Wrap columns: None, never [] / 0, and no names
recs0, rep0 = sa.parse_stage_csv(csv_text([], [(base("ACME"), [])]))
check(recs0[("ACME", "NSE")]["wrap_scans"] is None and recs0[("ACME", "NSE")]["wrap_match_count"] is None
      and rep0["wrap_scan_names"] == [], "W1: an export without the Wrap columns leaves both blank (None)")
# ticks only (no list, no count): read from the ticks
recs1, rep1 = sa.parse_stage_csv(csv_text(SCANS[:2], [(base("ACME"), [T, T]), (base("ZED"), ["", ""])]))
check(recs1[("ACME", "NSE")]["wrap_scans"] == SCANS[:2] and recs1[("ACME", "NSE")]["wrap_match_count"] == 2
      and recs1[("ZED", "NSE")]["wrap_match_count"] == 0, "W1: without the list or the count, the ticks decide both")
# list only (no tick columns): names come from the list
recs2, rep2 = sa.parse_stage_csv(csv_text(["Wrap Match Count", "wrap_combined_scans"],
                                          [(base("ACME"), ["1", "Scan Beta"]), (base("ZED"), ["0", ""])]))
check(recs2[("ACME", "NSE")]["wrap_scans"] == ["Scan Beta"] and rep2["wrap_scan_names"] == ["Scan Beta"]
      and recs2[("ZED", "NSE")]["wrap_match_count"] == 0, "W1: a list-only export is read from the list")
# a column with words in it is not a scan; a stray all-blank column outside the ticked run is not one either
recs3, rep3 = sa.parse_stage_csv(csv_text(["Notes", "Scan Beta", "Empty"], [(base("ACME"), ["hello", T, ""])]))
check(rep3["wrap_scan_names"] == ["Scan Beta"], f"W1: a column with words, or a blank one outside the ticks, is no scan ({rep3['wrap_scan_names']})")
check(sa.is_tick("\u2714") and sa.is_tick(" \u2713 ") and not sa.is_tick("Yes") and not sa.is_tick(""),
      "W1: check marks count as ticks; words and blanks do not")

# --- W2 stored ---------------------------------------------------------------------------------------------
matched, _u, _m = sa.match_to_universe(recs, ["ACME.NS", "ZED.BO", "QUX", "ODD.NS"])
data = sa.merge_upload({"meta": {}, "tickers": {}}, matched, "x.csv", wrap_names=rep["wrap_scan_names"])
check(data["meta"]["wrap_scan_names"] == SCANS and data["tickers"]["ACME.NS"]["wrap_match_count"] == 2,
      "W2: the upload stores each ticker's Wrap fields and the scan names in the meta")
again = sa.merge_upload(data, {"ACME.NS": recs0[("ACME", "NSE")]}, "old.csv", wrap_names=[])
check(again["meta"]["wrap_scan_names"] == SCANS and again["tickers"]["ACME.NS"]["wrap_scans"] is None
      and again["tickers"]["ZED.BO"]["wrap_scans"] == ["Scan Beta"],
      "W2: an upload without the Wrap columns keeps the old list; it blanks only the tickers it covers")
extra_name = {"meta": {"wrap_scan_names": ["Scan Beta"]}, "tickers": {"A": {"wrap_scans": ["scan beta", "Scan Zeta"]}}}
check(sa.wrap_scan_names(extra_name) == ["Scan Beta", "Scan Zeta"] and sa.wrap_scan_names({}) == [],
      "W2: wrap_scan_names = the meta's list plus any name a ticker carries that it lacks (case ignored)")
rows_app = [{"ticker": "ACME.NS", "last_close": 10.0}, {"ticker": "NOPE"}]
sa.apply_stage_to_rows(rows_app, data)
check(rows_app[0]["wrap_scans"] == ["Scan Alpha (early)", "Scan Delta + more"] and rows_app[0]["wrap_match_count"] == 2
      and rows_app[1]["wrap_scans"] is None and rows_app[1]["wrap_match_count"] is None,
      "W2: apply_stage_to_rows attaches both; a ticker no upload covers gets None")

# --- W3 the engine -----------------------------------------------------------------------------------------
r_hit = {"wrap_scans": ["Scan Beta", "Scan Alpha (early)"], "wrap_match_count": 2, "stage": "S2 Advancing"}
r_none = {"wrap_scans": [], "wrap_match_count": 0, "stage": "S2 Advancing"}
r_blank = {"wrap_scans": None, "wrap_match_count": None, "stage": "S2 Advancing"}
yes = {"type": "wrap_scan", "name": "scan  beta", "matched": True}
no = {"type": "wrap_scan", "name": "Scan Beta", "matched": False}
pf = lambda r, c: filters.passes_filter_chain(r, [c])
check(pf(r_hit, yes) and not pf(r_none, yes) and not pf(r_blank, yes), "W3: Yes = the list names it (case, spacing ignored)")
check(not pf(r_hit, no) and pf(r_none, no) and not pf(r_blank, no), "W3: No = checked and not matched; no Wrap data fails both")
bad = [{"type": "wrap_scan"}, {"type": "wrap_scan", "name": "", "matched": True},
       {"type": "wrap_scan", "name": "Scan Beta", "matched": "yes"}, {"type": "wrap_scan", "name": 5}]
check(not any(pf(r_hit, b) for b in bad), "W3: a malformed item fails, never raises")
grp = {"type": "any", "conditions": [{"type": "wrap_scan", "name": "Scan Gamma", "matched": True}, yes]}
check(pf(r_hit, grp) and not pf(r_none, grp), "W3: works inside an OR group")
check(filters.passes_filter_chain(r_hit, [yes, {"metric_a": "wrap_match_count", "operator": ">=", "compare_type": "value", "value": 2, "logic": "AND"}])
      and not filters.passes_filter_chain(r_hit, [{"metric_a": "wrap_match_count", "operator": ">=", "compare_type": "value", "value": 3}]),
      "W3: Wrap Match Count is a plain numeric metric")
check(filters.describe_filter(no, {}) == "Wrap scan: Scan Beta is No"
      and filters.describe_chain([yes, grp], {}) == "Wrap scan: scan  beta is Yes AND (Wrap scan: Scan Gamma is Yes OR Wrap scan: scan  beta is Yes)",
      "W3: described in words, a group parenthesised")
check(filters.describe_chain_with_values(r_hit, [yes], {}) == "Wrap scan: scan  beta is Yes", "W3: the alert preview describes it too")
check(filters.leaf_metrics(yes) == ["wrap_scans"] and alerts._metrics_used_in_conditions([yes]) == ["wrap_scans"],
      "W3: its metric is wrap_scans (a rule's Discord table shows the list)")
check(alerts._format_cell("wrap_scans", ["A", "B"]) == "A, B" and alerts._format_cell("wrap_scans", []) == "none",
      "W3: the Discord cell lists the names, not a Python list")
src_alerts = (REPO / "alerts.py").read_text()
check('"wrap_scan")' in src_alerts, "W3: a saved rule whose first item is a wrap_scan is current format (not the old-format stub)")

# --- W4 the Filters panel ----------------------------------------------------------------------------------
metrics = sd.get_filterable_metrics(dict(sd.DEFAULT_SETTINGS))
choices = qf.column_choices(metrics, SCANS)
labels = [c[0] for c in choices]
wi = labels.index("Wrap Match Count")
check([c for c in choices[wi + 1:wi + 5]] == [(f"Wrap scan: {n}", "wrap", n) for n in SCANS]
      and choices[wi][1] == "num", f"W4: one 'Wrap scan: <name>' entry per scan, right after Wrap Match Count (a number filter) ({labels[wi:wi + 5]})")
check("Wrap Scans" not in labels and not any(c[1] == "wrap" for c in qf.column_choices(metrics)),
      "W4: Wrap Scans itself is not a menu entry, and no entries without names")
tail = qf.column_choices({"RSI": "rsi"}, ["Scan Beta"])
check(tail[-1] == ("Wrap scan: Scan Beta", "wrap", "Scan Beta"), "W4: without the count column the scans go at the end")
s_yes, e1 = qf.make_wrap("Wrap scan: Scan Beta", "Scan Beta", "Yes")
s_no, e2 = qf.make_wrap("Wrap scan: Scan Beta", "Scan Beta", "No")
_, e3 = qf.make_wrap("Wrap scan: Scan Beta", "Scan Beta", None)
check(e1 is None and e2 is None and e3 and s_yes["matched"] is True and s_no["matched"] is False,
      "W4: Yes / No specs; no answer is an error")
check(qf.describe(s_yes) == "Wrap scan: Scan Beta is Yes" and qf.describe(s_no) == "Wrap scan: Scan Beta is No", "W4: described")
check(qf.passes(r_hit, s_yes) and not qf.passes(r_none, s_yes) and qf.passes(r_none, s_no) and not qf.passes(r_blank, s_no),
      "W4: the panel's spec evaluates like the engine")
check(len(qf.clean_specs([s_yes, {"kind": "bogus"}])) == 1, "W4: clean_specs keeps a wrap spec")
s_cnt, _ = qf.make_num("Wrap Match Count", "wrap_match_count", ">=", "1")
s_stage, _ = qf.make_cat("Stage (S1-S4)", "stage", ["S2"], kind="stage")
s_no2 = dict(s_no, join="OR")
specs = qf.normalize_joins([s_stage, s_yes, s_no2, s_cnt])
rule, err = qf.scan_rule(specs, "Wrap test", "ALL", [], {"type": "none"})
check(err is None and rule["conditions"][1]["type"] == "any"
      and rule["conditions"][1]["conditions"][0] == {"type": "wrap_scan", "name": "Scan Beta", "matched": True},
      f"W4: Save as scan writes wrap_scan items ({rule and rule['conditions']})")
pool = [r_hit, r_none, r_blank, dict(r_hit, stage="S4 Decline"), {"wrap_scans": ["Scan Gamma"], "wrap_match_count": 1, "stage": "S2 Advancing"}]
check([qf.passes_all(r, specs) for r in pool] == [filters.passes_filter_chain(r, rule["conditions"]) for r in pool]
      == [True, False, False, False, True], "W4: the saved scan selects exactly what the panel does")

# --- W5 the registry and publishing ------------------------------------------------------------------------
keys = [k for k, _ in sa.COLUMN_DEFS]
ti = keys.index("target_upside")
check(keys[ti + 1:ti + 3] == ["wrap_scans", "wrap_match_count"] and dict(sa.COLUMN_DEFS)["wrap_scans"] == "Wrap Scans"
      and dict(sa.COLUMN_DEFS)["wrap_match_count"] == "Wrap Match Count",
      "W5: the two columns follow Target Upside %")
check(not {"Wrap Scans", "Wrap Match Count"} & sa.DEFAULT_HIDDEN_LABELS and {"wrap_scans", "wrap_match_count"} <= set(sa.ROW_FIELDS),
      "W5: both stored per ticker and shown (owner, 2026-12-20: the agreed layout, column_layout.py)")
check(metrics.get("Wrap Match Count") == "wrap_match_count" and "Wrap Scans" not in metrics
      and "wrap_match_count" not in filters.CATEGORICAL_METRICS and "wrap_match_count" not in filters.TEXT_METRICS,
      "W5: Wrap Match Count is a numeric filter / alert metric; Wrap Scans is display-only")
defs = glossary.column_definitions(dict(sd.DEFAULT_SETTINGS), glossary.ema_col_labels(dict(sd.DEFAULT_SETTINGS)))
check(len(defs.get("Wrap Scans", "")) > 40 and len(defs.get("Wrap Match Count", "")) > 40 and "filter" in defs["Wrap Scans"].lower(),
      "W5: both have glossary text, and Wrap Scans says each scan is a filter")

import market_api  # noqa: E402
import market_lookup  # noqa: E402
import publish_market  # noqa: E402

stage_fields = [f for f, *_ in market_api.METRIC_GROUPS["stage"][1]]
check(stage_fields[stage_fields.index("target_upside") + 1:stage_fields.index("target_upside") + 3] == ["wrap_scans", "wrap_match_count"],
      "W5: the stage group (Claude chat, kg_market_catalog) carries both after Target Upside %")
check({"wrap_scans", "wrap_match_count"} <= set(market_lookup.STAGE_FIELDS), "W5: a live recompute keeps them (STAGE_FIELDS)")
mcp_src = (REPO / "api" / "mcp.py").read_text()
check("Wrap Scans" in mcp_src and "Wrap Match Count" in mcp_src and "Wrap scans" in mcp_src
      and mcp_src.count("weekly upload carries them") == 2,
      "W5: api/mcp.py's group help and instructions name them, and say they are blank unless the upload carries them")
snap = {"generated_at": "2026-12-19T05:00:00+00:00", "per_market": {"wl1": [
    {"ticker": "ACME.NS", "company_name": "Acme", "last_close": 10.0},
    {"ticker": "QUX", "company_name": "Qux", "last_close": 7.0}]}}
back = {"meta": data["meta"], "tickers": {t: dict(v, stage="S2 Advancing") for t, v in data["tickers"].items()}}
recs_p = {r["ticker"]: r for r in publish_market.screener_records(snap, {}, {}, dict(sd.DEFAULT_SETTINGS), stage=back)}
am, qm = recs_p["ACME.NS"]["metrics"], recs_p["QUX"]["metrics"]
check(am["wrap_scans"] == ["Scan Alpha (early)", "Scan Delta + more"] and am["wrap_match_count"] == 2
      and qm["wrap_scans"] == [] and qm["wrap_match_count"] == 0,
      "W5: the screener publish takes them from stage_analysis.json (0 / [] kept for a stock that matched none)")
sel = market_api.select_groups(recs_p["ACME.NS"], ["stage"])
check(sel.get("stage", {}).get("wrap_match_count") == 2 and sel["stage"].get("wrap_scans") == ["Scan Alpha (early)", "Scan Delta + more"],
      "W5: get_market_metrics' stage group returns them")
check(json.loads(json.dumps(recs_p["ACME.NS"]))["metrics"]["wrap_match_count"] == 2, "W5: the record is plain JSON")

# --- W6 the rendered table ---------------------------------------------------------------------------------
APP = tempfile.mkdtemp(prefix="wrap_app_")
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

TICKERS = ["ACME", "ZED", "QUX"]
json.dump({"wl1": {"label": "List 1", "benchmark": "SPY"}}, open("markets.json", "w"))
json.dump({"wl1": TICKERS}, open("watchlist.json", "w"))
json.dump({"all_invested": ["wl1"], "all_watchlist": ["wl1"]}, open("watchlist_groups.json", "w"))
json.dump({t: {"index": "S&P 500", "benchmark": "SPY"} for t in TICKERS}, open("ticker_index.json", "w"))
sbase = {"stage": "S2 Advancing", "stage_weeks": 5, "stage_mom": "Accelerating", "cheat_entry": "No", "pead": None,
         "stage_vol": "Rising", "uploaded": "2026-12-19"}
json.dump({"meta": {"uploaded_at": "2026-12-19T12:00:00Z", "source": "all.csv", "wrap_scan_names": SCANS}, "tickers": {
    "ACME": {**sbase, "wrap_scans": ["Scan Alpha (early)", "Scan Beta", "Scan Delta + more"], "wrap_match_count": 3},
    "ZED": {**sbase, "wrap_scans": [], "wrap_match_count": 0},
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


def first_table(at):
    return next(b.value for b in at.markdown if "<table" in b.value)


def headers(html):
    return [re.sub(r"<[^>]+>", "", h).strip() for h in re.findall(r"<th[^>]*>(.*?)</th>", html, re.S)]


def tickers_in(html):
    return [t for t in TICKERS if re.search(rf">{t}<", html)]


def row_cells(html, ticker):
    row = next(r for r in re.findall(r"<tr>(.*?)</tr>", html, re.S) if re.search(rf">{ticker}<", r))
    return re.findall(r"<td[^>]*>.*?</td>", row, re.S)


def shown(cell):
    m = re.search(r"<summary[^>]*>(.*?)</summary>", cell, re.S)
    return re.sub(r"<[^>]+>", "", m.group(1) if m else cell).strip()


def col_index(cols, label):
    return next(n for n, h in enumerate(cols) if h == label or h.startswith(label + " "))


# A fresh layout gets the owner's (column_layout.py, 2026-12-20): Wrap Match Count then Wrap Scans in the scans group.
at = render()
if run(at, "fresh render"):
    cols = headers(first_table(at))
    wm = col_index(cols, "Wrap Match Count")
    check(cols[wm + 1].startswith("Wrap Scans"), f"W6: a fresh layout shows Wrap Match Count then Wrap Scans ({cols[wm:wm + 2]})")
    menu = at.selectbox(key="qf_col_wl1").options
    check(all(f"Wrap scan: {n}" in menu for n in SCANS) and "Wrap Match Count" in menu,
          "W6: the Filters menu offers every Wrap scan (Scan Gamma, matched by none, included) and the count, shown or not")

# A layout that places them after Target Upside %.
placed = ["company_name", "stage", "stage_vol", "target_upside", "wrap_scans", "wrap_match_count", "pct_change_1d"]
json.dump({"layout_121926_applied": True, "thesis_122026_added": True, "order": placed, "stage_columns_added": True, "stage_vol_added": True, "stage_export_columns_added": True,
           "analyst_target_columns_added": True}, open("column_prefs.json", "w"))
at = render()
if run(at, "placed render"):
    html = first_table(at)
    cols = headers(html)
    tu = col_index(cols, "Target Upside %")
    check(cols[tu + 1].startswith("Wrap Scans") and cols[tu + 2].startswith("Wrap Match Count"),
          f"W6: placed, Wrap Scans and Wrap Match Count follow Target Upside % ({cols[tu + 1:tu + 3]})")
    a, z, qx = (row_cells(html, t) for t in ("ACME", "ZED", "QUX"))
    check(shown(a[tu + 1]) == "Scan Alpha (early), Scan Beta +1" and shown(a[tu + 2]) == "3"
          and "Scan Delta + more" in a[tu + 1], f"W6: ACME: two names and +1, every name on hover, the count ({shown(a[tu + 1])}, {shown(a[tu + 2])})")
    check(shown(z[tu + 1]) == "—" and shown(z[tu + 2]) == "0", f"W6: ZED matched none: a dash and 0 ({shown(z[tu + 1])}, {shown(z[tu + 2])})")
    check(shown(qx[tu + 1]) == "—" and shown(qx[tu + 2]) == "—", "W6: QUX has no Wrap data: dashes, not 0")
    saved = json.load(open("column_prefs.json"))["order"]
    check(saved[saved.index("target_upside") + 1:saved.index("target_upside") + 3] == ["wrap_scans", "wrap_match_count"],
          "W6: the placement is kept (other columns' own one-time migrations may add theirs)")

for answer, expect in (("Yes", ["ACME"]), ("No", ["ZED"])):
    spec, _ = qf.make_wrap("Wrap scan: Scan Beta", "Scan Beta", answer)
    at = render()
    at.session_state["qf_specs_wl1"] = [spec]
    if run(at, f"Wrap filter {answer}"):
        got = tickers_in(first_table(at))
        check(got == expect, f"W6: 'Wrap scan: Scan Beta is {answer}' leaves {expect} ({got})")
spec, _ = qf.make_num("Wrap Match Count", "wrap_match_count", ">=", "1")
at = render()
at.session_state["qf_specs_wl1"] = [spec]
if run(at, "count filter"):
    check(tickers_in(first_table(at)) == ["ACME"], "W6: 'Wrap Match Count >= 1' leaves ACME")

old_order = ["company_name", "stage", "stage_vol", "scans", "scan_count", "prev_mgmt", "target_avg", "target_upside",
             "pct_change_1d"]
json.dump({"layout_121926_applied": True, "thesis_122026_added": True, "order": old_order, "stage_columns_added": True, "stage_vol_added": True, "stage_export_columns_added": True,
           "analyst_target_columns_added": True}, open("column_prefs.json", "w"))
at = render()
if run(at, "old layout render"):
    order = json.load(open("column_prefs.json"))["order"]
    check(not {"wrap_scans", "wrap_match_count"} & set(order) and [k for k in order if k in old_order] == old_order,
          f"W6: an older saved layout is not given the Wrap columns, nothing in it moves ({order})")

shutil.rmtree(APP, ignore_errors=True)
print("FAILURES:", fails)
sys.exit(fails)
