"""The combined export's extra columns (owner, 2026-12-19): "keep screener data, keep file rs as well and all partly
and new columns ... covered in vercel mcp as well ... processed during upload".

The Dec 19 combined export adds ~57 columns to the Stage Analysis CSV: the export's own RS / Fast / Med / Slow / Beta
/ AvgVol figure, eleven named wrap-up scans as ticks, the wrap-up's counts, stage, ranks, trends, PEAD drift, result
date, delivery %, extra scans, warnings, sector, industry, surveillance and board, and its own price, 1M / 3M return
and market cap. It has no CE or PEAD column. Fixtures use the real file's cell shapes with invented tickers.

  E1  parsing: every kind (signed % + band, number + word, money with Cr/B/M, ticks, counts, lists, a "2" and a
      "Stage 4" wrap stage, dashes and NaN% blank, "None" kept as a word), CE / PEAD filled from wrap_cheat /
      wrap_pead_drift when the file has no column of its own (and counted), an older export leaves every extra
      None, a word outside its list kept as typed and reported, a number that is not one reported and dropped
  E2  the registry: the extras follow Target Upside %, show by default, carry glossary text, are filterable (the
      three lists display-only), the words are dropdowns, the texts kept out of Metric B; the screener's own
      columns (Last, RS-W, market cap) are untouched and the export's copies are labelled "(Export)"
  E3  published: the stage group carries them under the dashboard's labels and glossary text, a live recompute
      keeps them (market_lookup.STAGE_FIELDS), the screener publish takes them from stage_analysis.json,
      get_market_metrics returns them with trend, api/mcp.py names them
  E4  the rendered table: the extras follow Target Upside %, formatted (signed %, count, joined list, Yes/No), a
      stock no upload covers shows dashes; a layout saved before them gets them once, hiding one sticks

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


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


# --- E1 parsing --------------------------------------------------------------------------------------------
BASE = ["Ticker", "Exchange", "Watchlists", "Close", "Stage", "RS", "MOM", "AvgVol", "Fast", "Med", "Slow", "Beta",
        "Scans", "Scan Count", "Curr Mgmt Sentiment", "Curr Results", "Prev Mgmt Sentiment", "Prev Results",
        "Target Avg", "Target Median", "Target Min", "Target Max", "Analysts", "Target Upside %"]
TICKS = ["Early entry inside a base (cheat entry)", "New Stage 2", "Pullback to 40-week average in Stage 2",
         "New 52-week high today", "Smart money + breakout", "Quality at fair price", "Turnaround breaking out",
         "Quiet accumulation", "Under-owned growers", "Order book leaders", "Pullback to 50-day average in uptrend"]
WRAP = ["Wrap Match Count", "wrap_combined_scans", "wrap_bullish", "wrap_bearish", "wrap_net", "wrap_stage",
        "wrap_stage2_status", "wrap_weeks_stage2", "wrap_rs_rank", "wrap_mom_rank", "wrap_rs_trend", "wrap_cheat",
        "wrap_vol_trend", "wrap_pead_drift", "wrap_result_date", "wrap_delivery_pct", "wrap_extra_scans",
        "wrap_extra_count", "wrap_warnings", "wrap_warning_count", "wrap_sector", "wrap_industry", "wrap_rs_band",
        "wrap_mom_phase", "wrap_avg_wkly_value", "wrap_stage2_run_start", "wrap_return_stage2_run", "wrap_mktcap",
        "wrap_asm_esm_gsm", "wrap_days_flagged", "wrap_board", "wrap_price", "wrap_return_1m", "wrap_return_3m",
        "wrap_raw_rs", "wrap_raw_mom_7w", "wrap_current_streak", "wrap_pct_per_wk"]
HEADER = BASE + TICKS + WRAP


def row(ticker, exchange, **cells):
    d = {h: "" for h in HEADER}
    d.update({"Ticker": ticker, "Exchange": exchange, "Watchlists": "wl", "Close": "10",
              "Stage": "S1 - S2 (Developing 8P)", "MOM": "Strong ↑"})
    d.update({k.replace("__", " "): v for k, v in cells.items()})
    return d


def to_csv(header, rows):
    import csv
    import io
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=header)
    w.writeheader()
    for r in rows:
        w.writerow({k: r.get(k, "") for k in header})
    return buf.getvalue()


ACME = row("ACME", "NSE", RS="+1.0% Strong", AvgVol="948.54Cr Stable", Fast="-2.7%", Med="+4.2%", Slow="NaN%",
           Beta="1.11 Medium", **{"New Stage 2": "✓", "Quiet accumulation": "✓", "Wrap Match Count": "2",
                                  "wrap_combined_scans": "New Stage 2, Quiet accumulation", "wrap_bullish": "12",
                                  "wrap_bearish": "1", "wrap_net": "11", "wrap_stage": "2",
                                  "wrap_stage2_status": "Continues trend", "wrap_weeks_stage2": "6",
                                  "wrap_rs_rank": "71.7", "wrap_mom_rank": "90.3", "wrap_rs_trend": "Rising",
                                  "wrap_cheat": "Yes", "wrap_vol_trend": "Declining",
                                  "wrap_pead_drift": "Strong positive", "wrap_result_date": "4 Nov",
                                  "wrap_delivery_pct": "63.61", "wrap_extra_scans": "FIIs buying, Institutions up",
                                  "wrap_extra_count": "2", "wrap_warnings": "Distribution warning",
                                  "wrap_warning_count": "1", "wrap_sector": "FMCG", "wrap_industry": "Foods",
                                  "wrap_rs_band": "Above average", "wrap_mom_phase": "Accelerating",
                                  "wrap_avg_wkly_value": "180.55", "wrap_stage2_run_start": "2026-11-07",
                                  "wrap_return_stage2_run": "12.5", "wrap_mktcap": "6855.41",
                                  "wrap_asm_esm_gsm": "—", "wrap_board": "Main board", "wrap_price": "41.53",
                                  "wrap_return_1m": "-3.2", "wrap_return_3m": "8.1", "wrap_current_streak": "3",
                                  "wrap_pct_per_wk": "2.98"})
BIG = row("BIG", "NASDAQ", RS="-0.4% Weak", AvgVol="1.2B Rising", Beta="0.4 Low",
          **{"wrap_stage": "Stage 4", "wrap_pead_drift": "None", "wrap_cheat": "No", "wrap_rs_band": "Weak",
             "wrap_board": "Space station", "wrap_rs_rank": "high", "wrap_stage2_status": "—"})
ZED = row("ZED", "BSE", AvgVol="3.4M Drying Up", **{"wrap_pead_drift": "Weak neg", "wrap_mom_phase": "—",
                                                    "wrap_asm_esm_gsm": "ASM (Long-term) · Stage 1"})

records, report = sa.parse_stage_csv(to_csv(HEADER, [ACME, BIG, ZED]))
a, b, z = records[("ACME", "NSE")], records[("BIG", "OTHER")], records[("ZED", "BSE")]
check(all(k in a for k in sa.EXTRA_KEYS) and len(sa.EXTRA_KEYS) == len(sa.EXPORT_EXTRA_SPEC),
      "E1: a parsed record carries every extra field")
check(a["export_rs"] == 1.0 and a["export_rs_band"] == "Strong" and b["export_rs"] == -0.4
      and b["export_rs_band"] == "Weak", "E1: the export's RS keeps its figure and its band, separately")
check(a["export_fast"] == -2.7 and a["export_med"] == 4.2 and a["export_slow"] is None,
      "E1: Fast / Med / Slow are signed percents; NaN% is blank, not a bad value")
check(a["beta"] == 1.11 and a["beta_band"] == "Medium" and b["beta"] == 0.4 and b["beta_band"] == "Low",
      "E1: Beta: the number and the word")
check(a["avg_vol_value"] == 948.54e7 and b["avg_vol_value"] == 1.2e9 and z["avg_vol_value"] == 3.4e6,
      "E1: AvgVol's figure is read with its unit (Cr, B, M); its word stays Stage Vol")
check(a["stage_vol"] == "Stable" and z["stage_vol"] == "Drying Up", "E1: ...and Stage Vol is unchanged")
check(a["wrap_new_stage2"] == "Yes" and a["wrap_quiet_accumulation"] == "Yes" and a["wrap_pullback_40w"] == "No"
      and b["wrap_new_stage2"] == "No", "E1: a ticked scan reads Yes, an empty one No")
check(a["wrap_match_count"] == 2 and a["wrap_bullish"] == 12 and a["wrap_net"] == 11
      and a["wrap_combined_scans"] == ["New Stage 2", "Quiet accumulation"]
      and a["wrap_extra_scans"] == ["FIIs buying", "Institutions up"] and a["wrap_warnings"] == ["Distribution warning"],
      "E1: counts are whole numbers; scans and warnings are lists")
check(a["wrap_stage"] == "S2" and b["wrap_stage"] == "S4" and z["wrap_stage"] is None,
      "E1: the wrap stage reads '2' and 'Stage 4' alike as S1-S4; blank is None")
check(a["wrap_stage2_status"] == "Continues trend" and b["wrap_stage2_status"] is None and z["wrap_mom_phase"] is None,
      "E1: a dash is blank, not a value")
check(a["wrap_rs_rank"] == 71.7 and a["wrap_delivery_pct"] == 63.61 and a["wrap_mktcap"] == 6855.41
      and a["wrap_price"] == 41.53 and a["wrap_return_1m"] == -3.2 and a["wrap_pct_per_wk"] == 2.98,
      "E1: ranks, delivery, the export's market cap, price and returns are numbers")
check(a["wrap_sector"] == "FMCG" and a["wrap_industry"] == "Foods" and a["wrap_result_date"] == "4 Nov"
      and z["wrap_asm_esm_gsm"] == "ASM (Long-term) · Stage 1" and a["wrap_asm_esm_gsm"] is None,
      "E1: texts are kept as exported")
check(a["wrap_pead_drift"] == "Strong positive" and b["wrap_pead_drift"] == "None",
      "E1: PEAD Drift keeps the direction; 'None' is a word, not a blank")
# CE / PEAD from the wrap-up (owner: "fill from wrap")
check(a["cheat_entry"] == "Yes" and b["cheat_entry"] == "No" and z["cheat_entry"] is None,
      "E1: CE comes from wrap_cheat when the file has no CE column")
check(a["pead"] == "Strong" and b["pead"] == "No" and z["pead"] == "Weak",
      "E1: PEAD comes from wrap_pead_drift (Strong positive -> Strong, None -> No, Weak neg -> Weak)")
check(report["filled_from_wrap"] == {"CE": 2, "PEAD": 3}, f"E1: the fills are counted ({report['filled_from_wrap']})")
check(report["bad_values"].get("WRAP_BOARD") == ["Space station"] and b["wrap_board"] == "Space station",
      "E1: a word outside its list is kept as typed and reported")
check(report["bad_values"].get("WRAP_RS_RANK") == ["high"] and b["wrap_rs_rank"] is None,
      "E1: a number that is not one is reported and dropped")
check(set(report["bad_values"]) == {"WRAP_BOARD", "WRAP_RS_RANK"}, f"E1: nothing else reported ({report['bad_values']})")
# a CE / PEAD column of its own wins
with_ce = sa.parse_stage_csv(to_csv(HEADER + ["CE", "PEAD"], [{**ACME, "CE": "No", "PEAD": "Mod"}]))
check(with_ce[0][("ACME", "NSE")]["cheat_entry"] == "No" and with_ce[0][("ACME", "NSE")]["pead"] == "Mod"
      and with_ce[1]["filled_from_wrap"] == {"CE": 0, "PEAD": 0}, "E1: a file's own CE / PEAD wins over the wrap-up")
# an older export (no extra columns)
old = sa.parse_stage_csv(to_csv(BASE[:8] + ["CE", "PEAD"], [{**ACME, "CE": "No", "PEAD": "No"}]))[0][("ACME", "NSE")]
check(all(old[k] is None for k in sa.EXTRA_KEYS if k not in ("export_rs", "export_rs_band", "avg_vol_value"))
      and old["export_rs"] == 1.0 and old["wrap_new_stage2"] is None,
      "E1: an older export leaves the extras None (a tick it lacks is None, not No); its RS / AvgVol still read")
check(json.loads(json.dumps(a)) == a, "E1: the record is plain JSON")

# --- E2 the registry -------------------------------------------------------------------------------------
keys = [k for k, _l in sa.COLUMN_DEFS]
labels = dict(sa.COLUMN_DEFS)
i = keys.index("target_upside")
check(keys[i + 1:i + 1 + len(sa.SHOWN_EXTRA_KEYS)] == list(sa.SHOWN_EXTRA_KEYS)
      and all(k in sa.DEFAULT_VISIBLE_KEYS for k in sa.SHOWN_EXTRA_KEYS) and all(k in sa.ROW_FIELDS for k in sa.EXTRA_KEYS),
      "E2: the extras follow Target Upside %, are stored with the upload and show by default (owner: all shown)")
# Duplicates (owner, 2026-12-19): the export's version kept, the screener's own copy dropped -- the export's RS is what
# RS-W shows, CE / PEAD have no column (Wrap Cheat Entry and PEAD Drift do); all three are still stored.
check(sa.REPLACED_KEYS == ("export_rs", "cheat_entry", "pead")
      and not any(k in keys for k in sa.REPLACED_KEYS) and all(k in sa.ROW_FIELDS for k in sa.REPLACED_KEYS),
      "E2: the replaced duplicates are stored, not shown")
check(len(set(labels.values())) == len(labels), "E2: every Stage column label is unique")
st_ = dict(sd.DEFAULT_SETTINGS)
defs = glossary.column_definitions(st_, glossary.ema_col_labels(st_))
check(all(len(defs.get(labels[k], "")) > 40 for k in sa.SHOWN_EXTRA_KEYS), "E2: every extra column has glossary text")
metrics = sd.get_filterable_metrics(st_)
check(all(metrics.get(labels[k]) == k for k in sa.SHOWN_EXTRA_KEYS if k not in sa.EXTRA_LIST_KEYS)
      and not any(v in sa.REPLACED_KEYS for v in metrics.values())
      and not any(labels[k] in metrics for k in sa.EXTRA_LIST_KEYS),
      "E2: every extra is filterable but the three lists (Wrap Scans, Extra Scans, Warnings), display-only like Scans")
check(filters.CATEGORICAL_METRICS.get("wrap_stage") == ["S1", "S2", "S3", "S4"]
      and filters.CATEGORICAL_METRICS.get("wrap_new_stage2") == ["Yes", "No"]
      and filters.CATEGORICAL_METRICS.get("wrap_rs_band", [None])[0] == "Elite"
      and filters.CATEGORICAL_METRICS.get("beta_band") == ["Low", "Medium", "High", "Inverse"],
      "E2: the words are dropdowns, declared best-first")
check(all(k in filters.TEXT_METRICS for k in ("wrap_sector", "wrap_industry", "wrap_pead_drift", "wrap_asm_esm_gsm"))
      and "wrap_rs_rank" not in filters.TEXT_METRICS, "E2: the texts stay out of Metric B; the ranks are numbers")
rows = [{"ticker": "ACME", **a}, {"ticker": "BIG", **b}]
pick = lambda conds: [r["ticker"] for r in rows if filters.passes_filter_chain(r, conds)]
check(pick([{"metric_a": "wrap_rs_rank", "operator": ">=", "compare_type": "value", "value": "70"}]) == ["ACME"]
      and pick([{"metric_a": "wrap_stage", "operator": "in", "compare_type": "value", "value": ["S4"]}]) == ["BIG"]
      and pick([{"metric_a": "wrap_new_stage2", "operator": "in", "compare_type": "value", "value": ["Yes"]}]) == ["ACME"]
      and pick([{"metric_a": "beta", "operator": "<", "compare_type": "value", "value": "1"}]) == ["BIG"],
      "E2: a filter (and so an alert rule) reads a rank, the wrap stage, a tick and Beta")
check(all(labels[k].endswith("(Export)") for k in ("wrap_price", "wrap_mktcap", "wrap_return_1m", "wrap_return_3m"))
      and [labels[k] for k in ("export_fast", "export_med", "export_slow")] == ["Fast %", "Med %", "Slow %"]
      and not any(k in sa.ROW_FIELDS for k in ("last_close", "rs_weekly", "market_cap")),
      "E2: the screener's own Last and market cap are kept (owner), the export's copies say (Export); Fast / Med / Slow % "
      "are the EMA-distance columns now")

# --- E3 published to Claude chat and the research library ----------------------------------------------
import market_api  # noqa: E402
import market_lookup  # noqa: E402
import publish_market  # noqa: E402

stage_cat = [c for c in market_api.catalog(st_) if c["group"] == "stage"]
by_field = {c["field"]: c for c in stage_cat}
check(all(k in by_field and by_field[k]["label"] == labels[k] and by_field[k]["description"] == defs[labels[k]]
          for k in sa.SHOWN_EXTRA_KEYS) and not any(k in by_field for k in sa.REPLACED_KEYS),
      "E3: the stage group carries every extra under the dashboard's label and glossary text (owner: all in stage)")
check(all(k in market_lookup.STAGE_FIELDS for k in sa.SHOWN_EXTRA_KEYS), "E3: a live recompute keeps the stored extras")
snap = {"generated_at": "2026-12-19T05:00:00+00:00", "per_market": {"wl1": [
    {"ticker": "ACME.NS", "company_name": "Acme", "last_close": 40.0},
    {"ticker": "QUX", "company_name": "Qux", "last_close": 7.0}]}}
back = {"meta": {}, "tickers": {"ACME.NS": {**a, "uploaded": "2026-12-19"}}}
recs = {r["ticker"]: r for r in publish_market.screener_records(snap, {}, {}, st_, stage=back)}
am, qm = recs["ACME.NS"]["metrics"], recs["QUX"]["metrics"]
check(am["wrap_rs_rank"] == 71.7 and "export_rs" not in am and am["rs_weekly"] == 1.0 and am["wrap_sector"] == "FMCG"
      and am["wrap_combined_scans"] == ["New Stage 2", "Quiet accumulation"] and am["wrap_new_stage2"] == "Yes",
      "E3: the screener publish takes the extras from stage_analysis.json; rs_weekly is the export's RS")
check(am.get("last_close") == 40.0 and am["wrap_price"] == 41.53,
      "E3: ...and the screener's own close stays beside the export's price")
check(all(qm.get(k) is None for k in sa.EXTRA_KEYS), "E3: a stock no upload covers publishes none (it has no EMAs here)")
check(json.loads(json.dumps(recs["ACME.NS"])) == recs["ACME.NS"], "E3: the record is plain JSON")
sel = market_api.select_groups(recs["ACME.NS"], ["trend"])
check(sel.get("stage", {}).get("wrap_rs_rank") == 71.7 and sel["stage"].get("beta") == 1.11,
      "E3: asking for trend brings the stage group, the extras included (what get_market_metrics returns)")
mcp_src = (REPO / "api" / "mcp.py").read_text()
check(all(w in mcp_src for w in ("RS-W shows", "Beta", "Wrap Scans", "RS Rank", "warnings", "sector")),
      "E3: api/mcp.py's group help and tool text name the extras, so a client knows to ask the stage group")

# --- E4 the rendered table -------------------------------------------------------------------------------
APP = tempfile.mkdtemp(prefix="extras_app_")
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
json.dump({"meta": {"uploaded_at": "2026-12-19T12:00:00Z", "source": "combined.csv"}, "tickers": {
    "ACME": {**a, "stage": "S2 Advancing", "stage_prev": "S1 Accumulation", "stage_conf": "Developing",
             "stage_weeks": 8, "uploaded": "2026-12-19"},
    "ZED": {**z, "stage": "S2 Advancing", "stage_prev": "S1 Accumulation", "stage_conf": "Developing",
            "stage_weeks": 8, "uploaded": "2026-12-19"},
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
import stage_analysis as sa2  # noqa: E402

_settings = sd2.load_settings()
_, _as_of, _per_market = sd2.fetch_all_markets(settings=_settings)
sd2.save_data_snapshot(_as_of, _per_market, settings=_settings)

import breadth_charts  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

breadth_charts.is_mobile = lambda ua: False
LABELS = [lbl for k, lbl in sa2.COLUMN_DEFS if k in sa2.EXTRA_KEYS]
GAP_LABELS = ["Fast %", "Med %", "Slow %"]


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
    r = next(r for r in re.findall(r"<tr>(.*?)</tr>", html, re.S) if re.search(rf">{ticker}<", r))
    return re.findall(r"<td[^>]*>.*?</td>", r, re.S)


def shown(cell):
    m = re.search(r"<summary[^>]*>(.*?)</summary>", cell, re.S)
    return re.sub(r"<[^>]+>", "", m.group(1) if m else cell).strip()


def label_of(h):
    return next((lbl for lbl in sorted(LABELS + ["PEAD", "CE", "RS-W"], key=len, reverse=True)
                 if h == lbl or h.startswith(lbl + " ")), h)


at = render()
if run(at, "fresh render"):
    html = first_table(at)
    cols = [label_of(h) for h in headers(html)]
    tu = next(n for n, h in enumerate(cols) if h.startswith("Target Upside %"))
    check(cols[tu + 1:tu + 1 + len(LABELS)] == LABELS, "E4: the extras follow Target Upside %, in the export's order")
    cell = lambda t, lbl: shown(row_cells(html, t)[cols.index(lbl)])
    check(cell("ACME", "Fast %") == "-2.7%", "E4: signed percents")
    # The export left ACME's Slow % blank and covers QUX not at all: the screener's own weekly EMA distance stands in
    # (40W EMA / close - 1, worked out here independently from the snapshot row).
    _snap_rows = {r["ticker"]: r for rs_ in _per_market.values() for r in rs_}
    _gap = lambda t, ema: f"{(_snap_rows[t][ema] / _snap_rows[t]['last_close'] - 1) * 100:+.1f}%"
    check(cell("ACME", "Slow %") == _gap("ACME", "ema40") and cell("QUX", "Fast %") == _gap("QUX", "ema10"),
          f"E4: a blank Fast / Med / Slow % falls back to the screener's EMA distance ({cell('ACME', 'Slow %')}, {cell('QUX', 'Fast %')})")
    check(float(cell("ACME", "RS-W")) == 1.0,
          f"E4: RS-W shows the export's RS ({cell('ACME', 'RS-W')})")
    check(abs(float(cell("QUX", "RS-W")) - _snap_rows["QUX"]["rs_weekly"]) < 0.051,
          f"E4: ...and the screener's own RS-W where the upload has none ({cell('QUX', 'RS-W')})")
    check(cell("ACME", "Wrap Match Count") == "2" and cell("ACME", "Wrap Net") == "11"
          and cell("ACME", "Delivery %") == "63.6%" and cell("ACME", "Beta") == "1.11",
          "E4: counts are whole numbers, delivery an unsigned percent, Beta 2 decimals")
    check(cell("ACME", "Wrap Scans") == "New Stage 2, Quiet accumulation" and cell("ACME", "New Stage 2") == "Yes"
          and cell("ACME", "Sector") == "FMCG" and cell("ACME", "Wrap Stage") == "S2",
          "E4: a list is joined, a tick reads Yes, words as stored")
    check("PEAD" not in cols and "CE" not in cols and cell("ACME", "PEAD Drift") == "Strong positive"
          and cell("ACME", "Wrap Cheat Entry") == "Yes", "E4: no CE / PEAD columns; the wrap-up's show")
    check(all(cell("QUX", lbl) == "—" for lbl in LABELS if lbl not in GAP_LABELS),
          "E4: a stock no upload covers shows dashes, not None or nan")
    check(json.load(open("column_prefs.json")).get("export_extra_columns_added") is True,
          "E4: a fresh install records that the extras are placed")

# a layout saved before the extras existed
old_order = ["company_name", "stage", "pead", "stage_vol", "scans", "prev_mgmt", "target_avg", "target_upside",
             "pct_change_1d"]
json.dump({"order": old_order, "stage_columns_added": True, "stage_vol_added": True, "stage_export_columns_added": True,
           "analyst_target_columns_added": True, "strength_scans_added": True, "conviction_added": True},
          open("column_prefs.json", "w"))
at = render()
if run(at, "old layout render"):
    saved = json.load(open("column_prefs.json"))
    order = saved["order"]
    t = order.index("target_upside")
    check(order[t + 1:t + 1 + len(sa2.SHOWN_EXTRA_KEYS)] == list(sa2.SHOWN_EXTRA_KEYS)
          and [k for k in order if k in old_order] == [k for k in old_order if k != "pead"],
          f"E4: an old layout gets the extras once, right after Target Upside %, and nothing else moves ({[k for k in order if k not in sa2.EXTRA_KEYS]})")
    check(saved.get("export_extra_columns_added") is True, "E4: ...and the placement is recorded")
    picker = next(m for m in at.sidebar.multiselect if m.label == "Columns to show")
    picker.set_value([v for v in picker.value if v != "Sector"])
    if run(at, "hide Sector"):
        check("wrap_sector" not in json.load(open("column_prefs.json"))["order"], "E4: hiding Sector saves")
    at2 = render()
    if run(at2, "render after hiding"):
        check("wrap_sector" not in json.load(open("column_prefs.json"))["order"]
              and "Sector" not in [label_of(h) for h in headers(first_table(at2))],
              "E4: a column hidden on purpose is not put back on the next run")

shutil.rmtree(APP, ignore_errors=True)
print("FAILURES:", fails)
sys.exit(fails)
