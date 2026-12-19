"""Stage Analysis upload: parsing the TradingView + TheWrap CSV export, matching it to
the screener's tickers, storing it, and the columns it feeds.

The fixture has the real export's header and cell shapes with invented tickers
(ACME, ZED.NS, KAPPA.BO ...). What it pins:

  - "S1 - S2 (Developing 8P)" is previous - current (confidence, weeks); "S? - S?"
    is Unknown with no confidence or weeks, whatever "(Mature 0P)" follows it.
  - The export's bare symbols are matched to the tickers the watchlists hold through
    the Exchange column (NSE <-> .NS, BSE <-> .BO, anything else <-> no suffix), so one
    symbol on two exchanges is two different tickers.
  - An upload MERGES: tickers it lists are replaced, the rest are kept.
  - A value outside a column's vocabulary is blank and reported, never stored.
  - Every column is filterable, alertable, sortable best-first and has a definition.

Offline: no data files, no network.
"""

import ast
import json
import os
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import filters
import glossary
import github_sync
import stage_analysis as sa
import stock_data as sd

fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


import wrap_export_fixture as fx

ROWS = [
    fx.row("ACME", "NASDAQ", wrap_stage="2", wrap_mom_phase="Losing momentum", wrap_pead_drift="Strong positive",
           wrap_weeks_stage2="24"),
    fx.row("ZED", "NSE", wrap_stage="2", wrap_mom_phase="Declining", wrap_cheat="Yes", wrap_pead_drift="Weak",
           wrap_weeks_stage2="8"),
    fx.row("KAPPA", "BSE", wrap_stage="Stage 2", wrap_mom_phase="Accelerating", wrap_pead_drift="Moderate positive"),
    fx.row("NEWCO", "NSE", wrap_stage="", wrap_mom_phase="", wrap_cheat="", wrap_stage2_status="none",
           wrap_weeks_stage2=""),                                                       # no reading (too new)
    fx.row("DUP", "NSE", wrap_stage="3", wrap_stage2_status="Removed", wrap_weeks_stage2=""),  # one symbol, two exchanges
    fx.row("DUP", "NASDAQ", wrap_stage="1", wrap_stage2_status="none", wrap_weeks_stage2=""),
    fx.row("STRANGE", "NYSE", wrap_stage="4", wrap_mom_phase="Sideways", wrap_cheat="Maybe",
           wrap_pead_drift="Huge", wrap_rs_rank="high"),                                # words the export never used
    fx.row("BROKEN", "NYSE", wrap_stage="5"),
    fx.row("GHOST", "NSE", wrap_stage="3"),                                             # held on no watchlist
]


def csv_text(rows=ROWS, bom=False):
    return fx.export_csv(rows, bom=bom)


UNIVERSE = ["ACME", "ZED.NS", "KAPPA.BO", "NEWCO.NS", "DUP.NS", "DUP", "STRANGE", "BROKEN", "HELD.NS"]

# --- parsing ------------------------------------------------------------------
for text, want in (("2", "S2 Advancing"), ("Stage 4", "S4 Decline"), ("s1", "S1 Accumulation"), (" 3 ", "S3 Distribution"),
                   ("", None), (None, None), ("5", "?"), ("two", "?")):
    check(sa.parse_stage_digit(text) == want, f"wrap_stage {text!r} -> {want!r} (got {sa.parse_stage_digit(text)!r})")
for text, want in (("Weak neg", "Weak negative"), ("weak POS", "Weak positive"), ("Strong positive", "Strong positive"),
                   ("Moderate", "Moderate"), ("None", None), ("", None), ("Huge", "Huge")):
    check(sa.parse_pead(text) == want, f"PEAD {text!r} -> {want!r} (got {sa.parse_pead(text)!r})")
from datetime import date as _date
_dec = _date(2026, 12, 19)
for text, want in (("4 Nov", "2026-11-04"), ("Nov 12, 2026", "2026-11-12"), ("2026-10-29", "2026-10-29"),
                   ("25 Jan", "2027-01-25"), ("12 Jun", "2026-06-12"), ("30 Feb", None), ("soon", None), ("", None)):
    got = sa.parse_result_date(text, _dec)
    check(got == want, f"results date {text!r} (uploaded 19 Dec 2026) -> {want!r} (got {got!r})")
check(sa.stage_label({"stage": "S2 Advancing", "stage_weeks": 14}) == "S2 Advancing · 14w"
      and sa.stage_label({"stage": "S3 Distribution", "stage_weeks": 14}) == "S3 Distribution"
      and sa.stage_label({"stage": "S2 Advancing"}) == "S2 Advancing" and sa.stage_label({"stage": None}) == "—",
      "the Stage cell: the stage, and a Stage 2 run's weeks; an uncovered ticker is a dash")

records, report = sa.parse_stage_csv(csv_text(bom=True).encode("utf-8"), today=_dec)
check(report["rows"] == len(ROWS) and report["bad_stage"] == 1 and len(records) == len(ROWS),
      f"9 data rows read, the one wrap_stage outside 1-4 counted and kept with no Stage ({report['bad_stage']})")
check(records[("BROKEN", "OTHER")]["stage"] is None and records[("NEWCO", "NSE")]["stage"] is None,
      "a stage outside 1-4 and a blank one are no Stage (Expert Take Pending), the rest of the row kept")
check(report["bad_values"] == {"wrap_stage": ["5"], "wrap_mom_phase": ["Sideways"], "wrap_cheat": ["Maybe"],
                               "wrap_pead_drift": ["Huge"], "wrap_rs_rank": ["high"]},
      f"unknown words and unreadable numbers are reported by header ({report['bad_values']})")
strange = records[("STRANGE", "OTHER")]
check(strange["stage_mom"] == "Sideways" and strange["cheat_entry"] == "Maybe" and strange["pead"] == "Huge"
      and strange["wrap_rs_rank"] is None and strange["stage"] == "S4 Decline",
      "...an unknown word is kept as typed (owner: keep as typed), an unreadable number dropped")
check(records[("ACME", "OTHER")]["pead"] == "Strong positive" and records[("ZED", "NSE")]["cheat_entry"] == "Yes",
      "a UTF-8 BOM on the first header does not hide the Ticker column")
newco = records[("NEWCO", "NSE")]
check(newco["stage_mom"] is None and newco["cheat_entry"] is None and newco["wrap_s2_status"] is None
      and newco["stage_weeks"] is None, "blank cells and 'none' are no value")
z = records[("ZED", "NSE")]
check(z["stage"] == "S2 Advancing" and z["stage_weeks"] == 8 and z["stage_mom"] == "Declining" and z["stage_vol"] == "Rising"
      and z["wrap_s2_status"] == "Continues trend" and z["wrap_s2_start"] == "2026-09-11" and z["wrap_s2_return"] == 23.8
      and z["wrap_rs_rank"] == 80.5 and z["wrap_rs_band"] == "Strong" and z["wrap_rs_trend"] == "Rising"
      and z["wrap_bullish"] == 10 and z["wrap_bearish"] == 2 and z["wrap_net"] == 8 and z["wrap_sector"] == "Healthcare"
      and z["wrap_industry"] == "Pharma" and z["wrap_result_date"] == "2026-11-04" and z["wrap_delivery_pct"] == 45.5
      and z["wrap_asm"] is None and z["wrap_days_flagged"] is None and z["wrap_board"] == "Main board"
      and z["wrap_extra_scans"] == [] and z["wrap_extra_count"] == 0 and z["wrap_warnings"] == []
      and z["wrap_warning_count"] == 0 and z["scans"] is None and z["scan_count"] == 0,
      f"every TheWrap column is read into its field ({z})")
check(set(z) == set(sa.ROW_FIELDS), f"a record carries exactly ROW_FIELDS ({sorted(set(z) ^ set(sa.ROW_FIELDS))})")

for bad in ("Symbol,wrap_stage\nACME,2\n", "Ticker,Close\nACME,1\n", ""):
    try:
        sa.parse_stage_csv(bad)
        check(False, f"a file without Ticker and wrap_stage is refused ({bad[:20]!r})")
    except ValueError as e:
        check("Ticker" in str(e) and "wrap_stage" in str(e), f"a file without Ticker and wrap_stage is refused ({bad[:20]!r})")
try:
    sa.parse_stage_csv("Ticker,Exchange,Stage,MOM,CE,PEAD\nACME,NASDAQ,S1 - S2 (New 1P),Strong ↑,No,No\n")
    check(False, "the earlier export is refused")
except ValueError as e:
    check("earlier Stage Analysis export" in str(e) and "wrap_stage" in str(e),
          "the earlier export (a 'S1 - S2 (...)' Stage cell) is refused with a message saying which file to upload")
check(not hasattr(sa, "parse_stage_cell") and not hasattr(sa, "parse_avg_vol_label"),
      "the earlier export's readers are gone (owner, 2026-12-19: drop the old upload logic)")

# --- matching -------------------------------------------------------------------
matched, unmatched, missing = sa.match_to_universe(records, UNIVERSE)
check(matched["ZED.NS"]["stage"] == "S2 Advancing" and matched["KAPPA.BO"]["stage_mom"] == "Accelerating"
      and matched["ACME"]["stage_weeks"] == 24, "NSE -> .NS, BSE -> .BO, NASDAQ -> no suffix")
check(matched["DUP.NS"]["stage"] == "S3 Distribution" and matched["DUP"]["stage"] == "S1 Accumulation",
      "one symbol on two exchanges stays two tickers")
check(unmatched == ["GHOST"], f"a symbol on no watchlist is reported ({unmatched})")
check(missing == ["HELD.NS"], f"a held ticker the file lacks is reported ({missing})")
check(sa.ticker_region("zed.ns") == ("ZED", "NSE") and sa.ticker_region("KAPPA.BO") == ("KAPPA", "BSE")
      and sa.ticker_region("BRK-B") == ("BRK-B", "OTHER"), "ticker_region")

# --- storage: merge, load, save -----------------------------------------------------
d = tempfile.mkdtemp()
sa.STAGE_ANALYSIS_FILE = os.path.join(d, "stage_analysis.json")
check(sa.load_stage_analysis() == {"meta": {}, "tickers": {}}, "no file yet -> empty, not an error")
t1 = datetime(2026, 10, 25, 12, 0, tzinfo=timezone.utc)
first = sa.merge_upload(sa.load_stage_analysis(), matched, "all.csv", now=t1)
sa.save_stage_analysis(first)
check(sa.load_stage_analysis() == first and first["tickers"]["ZED.NS"]["uploaded"] == "2026-10-25"
      and first["meta"]["tickers_updated"] == len(matched), "saved and read back, each entry dated")

only_acme = {"ACME": {**matched["ACME"], "stage": "S3 Distribution"}}
t2 = datetime(2026, 11, 2, 12, 0, tzinfo=timezone.utc)
second = sa.merge_upload(first, only_acme, "one-list.csv", now=t2)
check(second["tickers"]["ACME"]["stage"] == "S3 Distribution" and second["tickers"]["ACME"]["uploaded"] == "2026-11-02",
      "a re-uploaded ticker is replaced and re-dated")
check(second["tickers"]["ZED.NS"] == first["tickers"]["ZED.NS"] and len(second["tickers"]) == len(first["tickers"]),
      "...and a ticker the new file lacks is kept untouched (a one-list export blanks nothing)")
check(first["tickers"]["ACME"]["stage"] == "S2 Advancing", "merge_upload does not mutate what it was given")

Path(sa.STAGE_ANALYSIS_FILE).write_text("{not json")
try:
    sa.load_stage_analysis()
    check(False, "a corrupt file raises")
except sd.DataFileError as e:
    check("stage_analysis.json" in str(e), "a corrupt file raises DataFileError naming it (never an empty default)")
Path(sa.STAGE_ANALYSIS_FILE).write_text(json.dumps([1, 2]))
check(sa.load_stage_analysis() == {"meta": {}, "tickers": {}}, "a file of the wrong shape reads as empty")

# --- rows ---------------------------------------------------------------------------
stored = second
rows = [{"ticker": "ACME"}, {"ticker": "ZED.NS"}, {"ticker": "HELD.NS"}]
sa.apply_stage_to_rows(rows, stored)
check(rows[1]["stage"] == "S2 Advancing" and rows[1]["stage_mom"] == "Declining" and rows[1]["cheat_entry"] == "Yes"
      and rows[1]["pead"] == "Weak" and rows[1]["stage_weeks"] == 8 and rows[1]["wrap_rs_band"] == "Strong",
      "a stored ticker gets every field")
check(all(rows[2][f] is None for f in sa.ROW_FIELDS) and "stage" in rows[2],
      "an unstored ticker gets the keys with None, never a missing key")

rows = [{"ticker": "ZED.NS", "trend": "Uptrend"}]
sd.apply_view_fields_to_rows(rows, fundamentals={}, expert_views={}, interested=set(), stage=stored)
check(rows[0]["stage"] == "S2 Advancing" and "expert_take" in rows[0],
      "apply_view_fields_to_rows attaches them, so alerts see them like the app does")

# --- filters, alerts, sorting -------------------------------------------------------
metrics = sd.get_filterable_metrics(dict(sd.DEFAULT_SETTINGS))
for key, label in sa.COLUMN_DEFS:
    if key in sa.DISPLAY_ONLY_KEYS:
        check(label not in metrics, f"{label!r} is display-only (a list of names has no filter that fits)")
    else:
        check(metrics.get(label) == key, f"{label!r} is filterable as {key}")
check(set(sa.CATEGORICAL_FIELDS) <= set(filters.CATEGORICAL_METRICS)
      and all(filters.CATEGORICAL_METRICS[k] == v for k, v in sa.CATEGORICAL_FIELDS.items()),
      "every categorical Stage field has its dropdown")
_numeric = ("stage_weeks", "wrap_rs_rank", "wrap_s2_return", "wrap_bullish", "wrap_bearish", "wrap_net",
            "wrap_delivery_pct", "wrap_days_flagged", "wrap_extra_count", "wrap_warning_count", "wrap_match_count")
check(not any(k in filters.CATEGORICAL_METRICS or k in filters.TEXT_METRICS for k in _numeric)
      and "stage" in filters.TEXT_METRICS and all(k in filters.TEXT_METRICS for k in sa.TEXT_FIELDS),
      "the counts and numbers stay numeric (filterable with > / <), the words and dates are text")
check(filters.CATEGORICAL_METRICS["stage"][0] == "S2 Advancing" and filters.CATEGORICAL_METRICS["stage"][-1] == "Unknown"
      and filters.CATEGORICAL_METRICS["stage_mom"] == ["Accelerating", "Recovering", "Losing momentum", "Declining"]
      and filters.CATEGORICAL_METRICS["pead"][0] == "Strong positive" and filters.CATEGORICAL_METRICS["pead"][-1] == "Strong negative"
      and filters.CATEGORICAL_METRICS["cheat_entry"][0] == "Yes" and filters.CATEGORICAL_METRICS["wrap_rs_band"][0] == "Elite"
      and filters.CATEGORICAL_METRICS["wrap_s2_status"][0] == "Continues trend",
      "every categorical is declared best-first")

row = rows[0]
check(filters.passes_filter(row, {"metric_a": "stage", "operator": "in", "compare_type": "value",
                                  "value": ["S2 Advancing", "S1 Accumulation"]}), "Stage in [S2, S1] matches an S2 row")
check(not filters.passes_filter(row, {"metric_a": "stage", "operator": "in", "compare_type": "value",
                                      "value": ["S4 Decline"]}), "...and not an S4 filter")
check(filters.passes_filter(row, {"metric_a": "stage_weeks", "operator": ">=", "compare_type": "value", "value": 5}),
      "S2 Weeks >= 5 compares as a number")
blank = {"ticker": "HELD.NS", "stage": None, "stage_weeks": None}
check(not filters.passes_filter(blank, {"metric_a": "stage", "operator": "in", "compare_type": "value",
                                        "value": ["S2 Advancing"]})
      and not filters.passes_filter(blank, {"metric_a": "stage_weeks", "operator": ">", "compare_type": "value",
                                            "value": 0}), "a ticker with no upload fails a Stage filter closed, never raises")

# --- the rest of the registry --------------------------------------------------------
check(("stage_analysis.json" in dict(github_sync.SYNCABLE_FILES)
       and "stage_analysis.json" not in github_sync.WORKFLOW_GENERATED_FILES
       and "stage_analysis.json" in github_sync.CONFIG_PULLABLE_FILES
       and "stage_analysis.json" in github_sync.DATA_FILES),
      "the file is synced, pulled and bootstrapped like the other user data, and never treated as workflow output")

defs = glossary.column_definitions(dict(sd.DEFAULT_SETTINGS), {"w_fast": "10 WEMA", "w_mid": "20 WEMA", "w_slow": "40 WEMA",
                                                                "d_fast": "10 DSMA", "d_mid": "50 DSMA", "d_slow": "200 DSMA"})
check(all(label in defs and len(defs[label]) > 20 for _key, label in sa.COLUMN_DEFS),
      "every column has a glossary definition")
tip = glossary.stage_tooltip({"stage": "S2 Advancing", "wrap_s2_status": "Continues trend", "stage_weeks": 8,
                              "wrap_s2_start": "2026-09-11", "wrap_s2_return": 23.8, "stage_uploaded": "2026-10-25"})
check("Stage 2 run: Continues trend" in tip and "In Stage 2 for 8 weeks (since 2026-09-11)" in tip
      and "+23.8%" in tip and "2026-10-25" in tip, f"the Stage tooltip: the Stage 2 run and the upload date ({tip!r})")
check("No Stage Analysis upload" in glossary.stage_tooltip({"stage": None})
      and "too little history" in glossary.stage_tooltip({"stage": "Unknown"}), "...and its two empty states")

app_tree = ast.parse((REPO / "app.py").read_text())
fn = next(n for n in ast.walk(app_tree) if isinstance(n, ast.FunctionDef) and n.name == "build_column_defs")
check(any(isinstance(n, ast.Starred) and getattr(n.value, "id", "") == "STAGE_COLUMN_DEFS" for n in ast.walk(fn)),
      "build_column_defs lists the Stage columns from the same list the filters use")
check(sa.DEFAULT_VISIBLE_KEYS == ("stage", "stage_mom", "cheat_entry", "pead", "stage_vol", "scans", "scan_count",
                                  "strength_scans", "curr_result", "curr_mgmt", "prev_result", "prev_mgmt",
                                  "target_avg", "target_median", "target_min", "target_max", "analysts", "target_upside")
      and sa.DEFAULT_HIDDEN_LABELS == {"Wrap Bullish", "Wrap Bearish", "Wrap Extra Count", "Wrap Warning Count", "S2 Weeks", "S2 Start"}
      and [k for k, _l in sa.COLUMN_DEFS[:18]] == list(sa.DEFAULT_VISIBLE_KEYS)
      and list(sa.EXPORT_COLUMN_KEYS) == [k for k, _l in sa.COLUMN_DEFS[5:12] if k not in sa.DERIVED_KEYS]
      and sa.DERIVED_KEYS == ("strength_scans",) and "strength_scans" not in sa.ROW_FIELDS,
      "stage, mom, CE, PEAD, Stage Vol, the six export columns, Strength Scans (after Scan Count, derived, not "
      "stored with the upload) and the six analyst-target columns show by default; every TheWrap column starts "
      "hidden (owner, 2026-12-19: visibility is decided later)")

# a lightweight job (the alert gate) must still import filters without numpy
imports = {n.module for n in ast.walk(ast.parse((REPO / "stage_analysis.py").read_text()))
           if isinstance(n, ast.ImportFrom)} | {a.name for n in ast.walk(ast.parse((REPO / "stage_analysis.py").read_text()))
                                                if isinstance(n, ast.Import) for a in n.names}
check(imports <= {"csv", "io", "math", "os", "re", "datetime", "json_store"}, f"stage_analysis stays stdlib-only ({sorted(imports)})")

# After an upload is pushed, the full data refresh starts (owner, 2026-11-07): its publish step sends the new Stage
# (and the Expert Take worked out with it) to the research library at once, not at the Worker's next window.
_calls = []
_real_cfg, _real_trigger = github_sync.get_github_config, github_sync.trigger_github_workflow
github_sync.get_github_config = lambda s=None: ("tok", "owner/repo", "main")
github_sync.trigger_github_workflow = lambda token, repo, workflow_file="x", ref="main", inputs=None: (
    _calls.append((token, repo, workflow_file, inputs)) or (True, "Workflow triggered successfully."))
_ok = github_sync.start_refresh_after_stage_upload()
def _boom(*a, **k): raise OSError("network down")
github_sync.trigger_github_workflow = _boom
_raised = github_sync.start_refresh_after_stage_upload()
github_sync.get_github_config = lambda s=None: (None, None, "main")
_none = github_sync.start_refresh_after_stage_upload()
github_sync.get_github_config, github_sync.trigger_github_workflow = _real_cfg, _real_trigger
check(_ok == (True, "Workflow triggered successfully.") and _calls == [("tok", "owner/repo", "data-refresh.yml", None)]
      and _raised[0] is False and "network down" in _raised[1] and _none[0] is False and "GITHUB_TOKEN" in _none[1],
      "a pushed upload starts data-refresh.yml with no inputs (a full run); no config or a failed request is reported, never raised")
_up = next(n for n in ast.walk(app_tree) if isinstance(n, ast.FunctionDef) and n.name == "render_stage_analysis_upload")
_src = ast.get_source_segment((REPO / "app.py").read_text(), _up)
check("started, why = start_refresh_after_stage_upload(st.secrets)" in _src
      and _src.index("push_all_config(") < _src.index("if ok:") < _src.index("start_refresh_after_stage_upload("),
      "the upload starts the refresh only after its push to the data repo succeeded")
_wf = (REPO / ".github/workflows/data-refresh.yml").read_text()
check("workflow_dispatch" in _wf and "publish_market.py screener" in _wf,
      "data-refresh.yml can be dispatched and ends with the library publish that reads stage_analysis.json")

print(f"\nFAILURES: {fails}")
sys.exit(1 if fails else 0)
