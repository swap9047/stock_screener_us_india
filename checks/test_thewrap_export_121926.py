"""The TradingView + TheWrap export as the only Stage Analysis upload (owner, 2026-12-19).

The earlier export (its "S1 - S2 (Developing 8P)" Stage cell, MOM / AvgVol / CE / PEAD) is no longer read; every
Stage column now comes from the wrap_* columns, and the export's other TheWrap columns are imported too.

  E1  parsing a full row: every field from its header (stage digit, weeks, momentum phase, cheat, PEAD drift, volume
      word, the Stage 2 run, signal counts, RS rank / band / trend, the lists and their counts, sector, industry,
      results date, the India-only columns), blanks and "None" / dashes as no value, US rows without the India-only
      columns
  E2  refused: the earlier export (named as such) and a file that is neither; a stage that is not 1-4 is counted,
      kept and left without a Stage
  E3  the results date: "4 Nov" (no year) is the date inside the window around the upload day, "Nov 12, 2026" and
      ISO read as written, a day that is not a date reported
  E4  the registry: every COLUMN_DEFS label has glossary text, the market_api stage group carries every stored
      field (Claude chat / the research library), a live recompute keeps them (STAGE_FIELDS), text fields are
      text filters, word fields dropdowns declared best-first, numbers numeric; every new column hidden by default
  E5  colours: every word of the momentum, PEAD, S2 status, RS band and RS trend lists has one in app.py
  E6  the filter engine reads the new fields: a number, a dropdown and a text condition
  E7  Expert Take: S1 early turn on Accelerating / Recovering, an S2 buy-zone Accumulate held on Losing momentum /
      Declining, the warnings as an FYI line that never changes the verdict, the context line names the S2 run and
      the RS rank

Offline: invented tickers, invented scans (checks/wrap_export_fixture.py).
"""

import re
import sys
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "checks"))

import expert_views as ev  # noqa: E402
import filters  # noqa: E402
import glossary  # noqa: E402
import market_api  # noqa: E402
import market_lookup  # noqa: E402
import stage_analysis as sa  # noqa: E402
import stock_data as sd  # noqa: E402
from wrap_export_fixture import HEADER, TICK, export_csv, row  # noqa: E402

fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


TODAY = date(2026, 12, 19)

# --- E1 a full row -------------------------------------------------------------------------------------------
CSV = export_csv([
    row("ACME", "NSE", cells={"Scan Alpha": TICK, "Scan Gamma": TICK, "Target Avg": "120", "Analysts": "4"},
        stockscans_scans="SS One, SS Two", stockscans_scan_count="2", wrap_combined_scans="Scan Alpha, Scan Gamma",
        **{"Wrap Match Count": "2"}, wrap_pead_drift="Moderate positive", wrap_extra_scans="Extra A, Extra B",
        wrap_extra_count="2", wrap_warnings="Warn One", wrap_warning_count="1", wrap_asm_esm_gsm="ASM Stage 1",
        wrap_days_flagged="3", wrap_board="SME"),
    row("USCO", "NASDAQ", wrap_stage="4", wrap_stage2_status="none", wrap_weeks_stage2="", wrap_stage2_run_start="",
        wrap_return_stage2_run="", wrap_mom_phase="Declining", wrap_rs_band="Weak", wrap_rs_trend="Sustained fall",
        wrap_pead_drift="Weak negative", wrap_delivery_pct="", wrap_asm_esm_gsm="", wrap_days_flagged="",
        wrap_board="", wrap_result_date="Nov 12, 2026", stockscans_scan_count=""),
    row("BARE", "BSE", wrap_stage="1", wrap_pead_drift="None", wrap_cheat="Yes", wrap_vol_trend="Drying Up",
        wrap_stage2_status="—", wrap_weeks_stage2="", wrap_mom_phase="Recovering", wrap_result_date="2027-01-15"),
], bom=True)
recs, rep = sa.parse_stage_csv(CSV, today=TODAY)
acme, us, bare = recs[("ACME", "NSE")], recs[("USCO", "OTHER")], recs[("BARE", "BSE")]
want = {"stage": "S2 Advancing", "stage_weeks": 14, "stage_mom": "Accelerating", "cheat_entry": "No",
        "pead": "Moderate positive", "stage_vol": "Rising", "scans": ["SS One", "SS Two"], "scan_count": 2,
        "curr_mgmt": "Neutral", "curr_result": "Average", "target_avg": 120.0, "analysts": 4,
        "wrap_scans": ["Scan Alpha", "Scan Gamma"], "wrap_match_count": 2,
        "wrap_extra_scans": ["Extra A", "Extra B"], "wrap_extra_count": 2, "wrap_warnings": ["Warn One"],
        "wrap_warning_count": 1, "wrap_bullish": 10, "wrap_bearish": 2, "wrap_net": 8,
        "wrap_s2_status": "Continues trend", "wrap_s2_start": "2026-09-11", "wrap_s2_return": 23.8,
        "wrap_rs_rank": 80.5, "wrap_rs_band": "Strong", "wrap_rs_trend": "Rising", "wrap_sector": "Healthcare",
        "wrap_industry": "Pharma", "wrap_result_date": "2026-11-04", "wrap_delivery_pct": 45.5,
        "wrap_asm": "ASM Stage 1", "wrap_days_flagged": 3, "wrap_board": "SME"}
diff = {k: (acme.get(k), v) for k, v in want.items() if acme.get(k) != v}
check(not diff, f"E1: every field of a full row is read from its header ({diff})")
check(set(acme) == set(sa.ROW_FIELDS), f"E1: a record carries exactly ROW_FIELDS ({set(acme) ^ set(sa.ROW_FIELDS)})")
check(us["stage"] == "S4 Decline" and us["wrap_s2_status"] is None and us["stage_weeks"] is None
      and us["wrap_s2_start"] is None and us["wrap_s2_return"] is None and us["pead"] == "Weak negative"
      and us["stage_mom"] == "Declining" and us["wrap_rs_band"] == "Weak" and us["wrap_rs_trend"] == "Sustained fall",
      f"E1: a Stage 4 row has no Stage 2 run ('none' and blanks are no value) ({us['wrap_s2_status']})")
check(us["wrap_delivery_pct"] is None and us["wrap_asm"] is None and us["wrap_days_flagged"] is None
      and us["wrap_board"] is None and us["scan_count"] is None,
      "E1: a US row has none of the India-only columns (blank, never 0)")
check(bare["stage"] == "S1 Accumulation" and bare["pead"] is None and bare["cheat_entry"] == "Yes"
      and bare["stage_vol"] == "Drying Up" and bare["wrap_s2_status"] is None and bare["stage_mom"] == "Recovering",
      "E1: 'None' PEAD and a dash S2 status are no value; a BOM on the header is ignored")
check(rep["rows"] == 3 and rep["bad_stage"] == 0 and rep["bad_values"] == {} and rep["wrap_scan_names"] == ["Scan Alpha", "Scan Beta", "Scan Gamma"],
      f"E1: nothing reported, the scans named in file order ({rep})")
check(sa.stage_label({"stage": "S2 Advancing", "stage_weeks": 14}) == "S2 Advancing · 14w"
      and sa.stage_label({"stage": "S4 Decline", "stage_weeks": None}) == "S4 Decline",
      "E1: the Stage cell reads 'S2 Advancing · 14w', and a stage without a run just its name")

# --- E2 refused / a bad stage ---------------------------------------------------------------------------------
old = "Ticker,Exchange,Stage,MOM,AvgVol,CE,PEAD\nACME,NSE,S1 - S2 (Developing 8P),Strong ↑,1Cr Rising,No,No\n"
try:
    sa.parse_stage_csv(old)
    check(False, "E2: the earlier export is refused")
except ValueError as e:
    check("earlier Stage Analysis export" in str(e) and "wrap_stage" in str(e), f"E2: the earlier export is refused, by name ({e})")
try:
    sa.parse_stage_csv("Name,Price\nACME,10\n")
    check(False, "E2: an unrelated file is refused")
except ValueError as e:
    check("not the TradingView + TheWrap export" in str(e), "E2: an unrelated file is refused")
bad_recs, bad_rep = sa.parse_stage_csv(export_csv([row("ACME", wrap_stage="7"), row("ZED", wrap_stage="Stage 2")]))
check(bad_rep["bad_stage"] == 1 and bad_recs[("ACME", "NSE")]["stage"] is None and bad_recs[("ZED", "NSE")]["stage"] == "S2 Advancing"
      and bad_rep["bad_values"].get("wrap_stage") == ["7"],
      "E2: a stage outside 1-4 is counted and named, the row kept with no Stage; 'Stage 2' reads as S2")

# --- E3 the results date --------------------------------------------------------------------------------------
# 10 Mar 2026 is 284 days back, past the window (275), so it is next March
cases = [("4 Nov", "2026-11-04"), ("12 Feb", "2027-02-12"), ("10 Apr", "2026-04-10"), ("10 Mar", "2027-03-10"), ("Nov 12, 2026", "2026-11-12"),
         ("2027-01-15", "2027-01-15"), ("", None), ("soon", None)]
got = [(t, sa.parse_result_date(t, TODAY)) for t, _ in cases]
check(got == cases, f"E3: no-year dates fall in the window around the upload day, full dates as written ({got})")
r3, rep3 = sa.parse_stage_csv(export_csv([row("ACME", wrap_result_date="soon")]), today=TODAY)
check(r3[("ACME", "NSE")]["wrap_result_date"] is None and rep3["bad_values"].get("wrap_result_date") == ["soon"],
      "E3: a results day that is not a date is reported, not stored")

# --- E4 the registry ------------------------------------------------------------------------------------------
settings = dict(sd.DEFAULT_SETTINGS)
defs = glossary.column_definitions(settings, glossary.ema_col_labels(settings))
missing = [lbl for _k, lbl in sa.COLUMN_DEFS if len(defs.get(lbl, "")) < 30]
check(not missing, f"E4: every Stage Analysis column has glossary text ({missing})")
grp = [f for f, *_ in dict(market_api.METRIC_GROUPS)["stage"][1]]
stored = [k for k, _ in sa.COLUMN_DEFS if k not in sa.DERIVED_KEYS]
check(not [k for k in stored if k not in grp], f"E4: the stage group publishes every stored field ({[k for k in stored if k not in grp]})")
check(not set(stored) - set(market_lookup.STAGE_FIELDS), "E4: a live recompute keeps every stored field (STAGE_FIELDS)")
check(not {"stage_prev", "stage_conf"} & (set(grp) | set(sa.ROW_FIELDS)),
      "E4: the earlier export's previous stage and confidence are gone everywhere")
check(set(sa.TEXT_FIELDS) <= filters.TEXT_METRICS and not set(sa.TEXT_FIELDS) & set(filters.CATEGORICAL_METRICS),
      "E4: sector, industry, ASM/ESM/GSM, S2 start and the results date are text filters")
check(filters.CATEGORICAL_METRICS["stage_mom"] == ["Accelerating", "Recovering", "Losing momentum", "Declining"]
      and filters.CATEGORICAL_METRICS["wrap_rs_band"][0] == "Elite" and filters.CATEGORICAL_METRICS["wrap_rs_band"][-1] == "Very weak"
      and filters.CATEGORICAL_METRICS["wrap_s2_status"] == sa.S2_STATUS_VALUES
      and filters.CATEGORICAL_METRICS["pead"][0] == "Strong positive" and filters.CATEGORICAL_METRICS["pead"][-1] == "Strong negative",
      "E4: the word fields are dropdowns declared best-first")
metrics = sd.get_filterable_metrics(settings)
nums = ["wrap_rs_rank", "wrap_net", "wrap_s2_return", "wrap_delivery_pct", "wrap_days_flagged", "wrap_extra_count",
        "wrap_warning_count", "stage_weeks"]
check(all(k in metrics.values() for k in nums) and not set(nums) & (filters.TEXT_METRICS | set(filters.CATEGORICAL_METRICS)),
      "E4: the counts, ranks and percentages are numeric filters")
check(sa.DEFAULT_HIDDEN_LABELS == {"Wrap Bullish", "Wrap Bearish", "Wrap Extra Count", "Wrap Warning Count", "S2 Weeks", "S2 Start"} and sa.DEFAULT_HIDDEN_LABELS <= {lbl for _k, lbl in sa.COLUMN_DEFS},
      "E4: only the six columns another column shows are hidden by default (owner, 2026-12-20)")

# --- E5 colours -------------------------------------------------------------------------------------------------
src = (REPO / "app.py").read_text()


def colour_map(name):
    m = re.search(name + r" = \{(.*?)\}", src, re.S)
    return dict(re.findall(r'"([^"]+)":\s*"(#[0-9a-fA-F]{6})"', m.group(1))) if m else {}


for name, vocab in (("STAGE_MOM_COLORS", sa.STAGE_MOM_VALUES), ("PEAD_COLORS", sa.PEAD_VALUES),
                    ("S2_STATUS_COLORS", sa.S2_STATUS_VALUES), ("RS_BAND_COLORS", sa.RS_BAND_VALUES),
                    ("RS_TREND_COLORS", sa.RS_TREND_VALUES)):
    cmap = colour_map(name)
    check(set(vocab) <= set(cmap), f"E5: {name} colours every word ({sorted(set(vocab) - set(cmap))})")
check(colour_map("STAGE_MOM_COLORS")["Accelerating"] == "#1e8449" and colour_map("STAGE_MOM_COLORS")["Declining"] == "#c0392b",
      "E5: momentum runs green (Accelerating) to red (Declining)")

# --- E6 the filter engine ---------------------------------------------------------------------------------------
r = {"wrap_rs_rank": 80.5, "wrap_s2_status": "Resumed", "wrap_sector": "Healthcare", "stage_mom": "Accelerating"}
check(filters.passes_filter(r, {"metric_a": "wrap_rs_rank", "operator": ">=", "compare_type": "value", "value": "70"})
      and not filters.passes_filter(r, {"metric_a": "wrap_rs_rank", "operator": ">", "compare_type": "value", "value": "90"}),
      "E6: a number condition on Wrap RS Rank")
check(filters.passes_filter(r, {"metric_a": "wrap_s2_status", "operator": "in", "compare_type": "value", "value": ["Resumed", "Re-entry"]}),
      "E6: a dropdown condition on S2 Status")
check(filters.passes_filter(r, {"metric_a": "wrap_sector", "operator": "==", "compare_type": "value", "value": "Healthcare"}),
      "E6: a text condition on Sector")
check(not filters.passes_filter({}, {"metric_a": "wrap_rs_rank", "operator": ">=", "compare_type": "value", "value": "70"}),
      "E6: a stock with no upload fails a condition on it (fails closed)")

# --- E7 Expert Take ---------------------------------------------------------------------------------------------
def take(**kw):
    base = {"ticker": "ACME", "ta_rules": "Maintain/Add", "last_close": 100.0, "ema10": 100.0, "stage": "S2 Advancing",
            "stage_mom": "Accelerating"}
    return ev.expert_take_for_row({**base, **kw}, None)


v = take()
check(v["verdict"] == "ACCUMULATE", f"E7: S2, Maintain/Add, at the 10W EMA, momentum Accelerating: Accumulate ({v['verdict']})")
for mom in ("Losing momentum", "Declining"):
    v = take(stage_mom=mom)
    check(v["verdict"] == "HOLD" and mom in " ".join(v.get("reasons") or [v.get("summary", "")]),
          f"E7: the same buy zone with Stage Mom {mom}: Hold, and the reason says why ({v['verdict']})")
for mom, want_v in (("Accelerating", "Accumulate"), ("Recovering", "Accumulate"), ("Losing momentum", "Hold")):
    v = take(stage="S1 Accumulation", stage_mom=mom, ta_rules="Exit")
    check(v["verdict"] == ("ACCUMULATE" if want_v == "Accumulate" else "CAUTION"),
          f"E7: S1 with Stage Mom {mom} (TA Exit): {'an early Accumulate' if want_v == 'Accumulate' else 'no early turn, TA Exit -> Caution'} ({v['verdict']})")
plain = take()
warned = take(wrap_warnings=["Warn One", "Warn Two"])
text = str(warned)
check(warned["verdict"] == plain["verdict"] and "FYI, not counted: Warn One; Warn Two" in text,
      "E7: the export's warnings are an FYI line and never change the verdict")
ctx = str(take(wrap_s2_status="Resumed", stage_weeks=6, wrap_rs_rank=91.2, wrap_rs_band="Elite"))
check("S2 run Resumed (6w)" in ctx and "Wrap RS rank 91.2 (Elite)" in ctx,
      "E7: the context line names the Stage 2 run and the export's RS rank")

print(f"FAILURES: {fails}")
sys.exit(1 if fails else 0)
