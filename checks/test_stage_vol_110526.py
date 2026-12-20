"""Stage Vol: the export's volume word (owner, 2026-11-05; read from TheWrap's wrap_vol_trend since 2026-12-19).

V1 parse_word reads the word case-insensitively; the five words are declared best-first.
V2 parse_stage_csv fills stage_vol per row; a word outside the vocabulary is kept as typed and named
   in the preview under its header; a blank or "None" cell is blank and not reported.
V3 The field travels like Stage Mom: stored by merge_upload, attached by apply_stage_to_rows
   (a ticker with no upload gets None, never a missing key).
V4 It is a column, a filterable categorical with the five values best-first, in the glossary
   and in the market_api stage group, so the screen and the research library agree.
V5 The cell is coloured by its word (the same map the table uses) and a blank is unstyled.

Offline: invented tickers and an invented export (checks/wrap_export_fixture.py).
"""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "checks"))

import stage_analysis as sa
from wrap_export_fixture import export_csv, row

fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


# --- V1 the word --------------------------------------------------------------------------------
for text, want in {"Stable": "Stable", "rising": "Rising", "DRYING UP": "Drying Up", " Explosive ": "Explosive",
                   "Surging": None, "": None}.items():
    check(sa.parse_word(text, sa.STAGE_VOL_VALUES) == want, f"V1: {text!r} -> {want!r}")
check(sa.STAGE_VOL_VALUES == ["Explosive", "Rising", "Stable", "Declining", "Drying Up"],
      "V1: the five words, best-first (a surge, growing, flat, shrinking, dried up)")

# --- V2 the export ------------------------------------------------------------------------------
CSV = export_csv([
    row("ACME", "NASDAQ", wrap_vol_trend="Rising"),
    row("ZED", "NSE", wrap_vol_trend="Explosive"),
    row("QUX", "BSE", wrap_vol_trend="drying up"),
    row("ODD", "NSE", wrap_vol_trend="Surging"),
    row("NOVOL", "NSE", wrap_vol_trend=""),
    row("NONE", "NSE", wrap_vol_trend="None"),
])
records, report = sa.parse_stage_csv(CSV)
check(records[("ACME", "OTHER")]["stage_vol"] == "Rising" and records[("ZED", "NSE")]["stage_vol"] == "Explosive"
      and records[("QUX", "BSE")]["stage_vol"] == "Drying Up", "V2: the word is read off each row, in its canonical case")
check(records[("ODD", "NSE")]["stage_vol"] == "Surging" and report["bad_values"].get("wrap_vol_trend") == ["Surging"],
      f"V2: an unknown word is kept as typed and named in the preview ({report['bad_values']})")
check(records[("NOVOL", "NSE")]["stage_vol"] is None and records[("NONE", "NSE")]["stage_vol"] is None
      and report["bad_values"].get("wrap_vol_trend") == ["Surging"],
      "V2: a blank or None cell is blank and not reported as a bad value")

# --- V3 stored and attached ---------------------------------------------------------------------
matched, _unmatched, _missing = sa.match_to_universe(records, ["ACME", "ZED.NS", "QUX.BO"])
stored = sa.merge_upload({"meta": {}, "tickers": {}}, matched, "x.csv")
check(stored["tickers"]["ZED.NS"]["stage_vol"] == "Explosive" and stored["tickers"]["QUX.BO"]["stage_vol"] == "Drying Up",
      "V3: merge_upload stores the word per ticker")
rows = [{"ticker": "ACME"}, {"ticker": "ZED.NS"}, {"ticker": "NOPE"}]
sa.apply_stage_to_rows(rows, stored)
check([r["stage_vol"] for r in rows] == ["Rising", "Explosive", None], "V3: apply_stage_to_rows attaches it, None for an uncovered ticker")
check("stage_vol" in sa.ROW_FIELDS, "V3: it is one of the stored row fields")

# --- V4 registered everywhere a column must be -----------------------------------------------------
import filters
import glossary
import market_api
from stock_data import get_filterable_metrics, DEFAULT_SETTINGS

check(("stage_vol", "Stage Vol") in sa.COLUMN_DEFS and "stage_vol" in sa.DEFAULT_VISIBLE_KEYS
      and "Stage Vol" not in sa.DEFAULT_HIDDEN_LABELS, "V4: a column, shown by default")
check(filters.CATEGORICAL_METRICS.get("stage_vol") == sa.STAGE_VOL_VALUES, "V4: a categorical filter with the five values")
metrics = get_filterable_metrics(DEFAULT_SETTINGS)
check(any(v == "stage_vol" for v in (metrics.values() if isinstance(metrics, dict) else [m[0] for m in metrics])) or "Stage Vol" in str(metrics),
      "V4: it is offered in the condition builder")
defs = glossary.column_definitions(dict(DEFAULT_SETTINGS), glossary.ema_col_labels(dict(DEFAULT_SETTINGS)))
check("Stage Vol" in defs and "separate from Vol Trend" in defs["Stage Vol"], "V4: the glossary explains it")
grp = dict(market_api.METRIC_GROUPS)["stage"][1]
check(any(f == "stage_vol" and lbl == "Stage Vol" for f, lbl, *_ in grp), "V4: the research library's stage group carries it")

# --- V5 colours ---------------------------------------------------------------------------------
import re
src = (REPO / "app.py").read_text()
m = re.search(r"STAGE_VOL_COLORS = \{([^}]*)\}", src)
colors = dict(re.findall(r'"([^"]+)":\s*"(#[0-9a-fA-F]{6})"', m.group(1))) if m else {}
check(set(colors) == set(sa.STAGE_VOL_VALUES), f"V5: every word has a colour ({sorted(colors)})")
check(colors.get("Explosive") == "#1e8449" and colors.get("Drying Up") == "#c0392b", "V5: a surge is green and dried-up volume red")
check('col == "Stage Vol"' in src and "STAGE_VOL_COLORS.get(val)" in src, "V5: style_row colours the Stage Vol cell by its word")

print(f"FAILURES: {fails}")
sys.exit(1 if fails else 0)
