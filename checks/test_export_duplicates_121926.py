"""Duplicates between the combined Stage export and the screener (owner, 2026-12-19): "in case of duplicates keep wrap
or export version, drop the screener calculated version" -- RS-W shows the export's RS, CE / PEAD give way to Wrap Cheat
Entry / PEAD Drift, Fast / Med / Slow % stand for the EMA distance; price, returns and market cap stay the screener's.
A stock the export does not cover falls back to the screener's own value; Trend, Conviction and alert rules keep the
computed RS-W (owner: display and Claude chat only).

  D1  fill_export_fallbacks: an upload's own values win; Wrap Cheat Entry from CE, PEAD Drift from PEAD (words mapped),
      Fast / Med / Slow % from the weekly EMAs (EMA / close - 1, negative = price above), nothing without a close
  D2  shown_rs_weekly: the export's RS where present (0.0 included), else the computed one
  D3  apply_stage_to_rows leaves the row's own rs_weekly alone (alerts and Trend read it), and a filter on RS-W uses it
  D4  the publish: rs_weekly is the export's RS, the row passed in is not changed, a stock with no upload gets the
      computed RS and EMA gaps; CE / PEAD / export_rs are not published; the screener's price fields are untouched

Offline: invented tickers, no data files.
"""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

import filters  # noqa: E402
import market_api as ma  # noqa: E402
import stage_analysis as sa  # noqa: E402

FAILURES = 0
PASSES = 0


def check(cond, label):
    global FAILURES, PASSES
    if cond:
        PASSES += 1
        print(f"PASS {label}")
    else:
        FAILURES += 1
        print(f"FAIL {label}")


# --- D1 ---------------------------------------------------------------------------------------------------
r = sa.fill_export_fallbacks({"cheat_entry": "Yes", "pead": "Mod", "last_close": 110.0,
                              "ema10": 100.0, "ema20": 121.0, "ema40": None})
check(r["wrap_cheat"] == "Yes" and r["wrap_pead_drift"] == "Moderate",
      f"D1: Wrap Cheat Entry / PEAD Drift take the old CE / PEAD ({r.get('wrap_cheat')}, {r.get('wrap_pead_drift')})")
check(r["export_fast"] == round((100 / 110 - 1) * 100, 1) and r["export_fast"] < 0 and r["export_med"] == 10.0
      and r.get("export_slow") is None,
      f"D1: Fast / Med % from the EMAs, negative when the price is above; no EMA, no figure ({r.get('export_fast')}, "
      f"{r.get('export_med')}, {r.get('export_slow')})")
own = sa.fill_export_fallbacks({"cheat_entry": "Yes", "pead": "Strong", "wrap_cheat": "No",
                                "wrap_pead_drift": "Strong negative", "export_fast": -2.7, "last_close": 50.0, "ema10": 60.0})
check(own["wrap_cheat"] == "No" and own["wrap_pead_drift"] == "Strong negative" and own["export_fast"] == -2.7,
      "D1: the upload's own values win")
check({sa.fill_export_fallbacks({"pead": p})["wrap_pead_drift"] for p in ("Strong", "Weak", "No")} == {"Strong", "Weak", "None"},
      "D1: the other PEAD words map to PEAD Drift's")
none = sa.fill_export_fallbacks({"ema10": 5.0, "last_close": None})
check(none.get("export_fast") is None and none.get("wrap_cheat") is None, "D1: no close, no gap; no CE, no cheat entry")
check(sa.fill_export_fallbacks({"ema10": "x", "last_close": 0}).get("export_fast") is None, "D1: junk never raises")

# --- D2 ---------------------------------------------------------------------------------------------------
check(sa.shown_rs_weekly({"export_rs": 4.3, "rs_weekly": 4.1}) == 4.3
      and sa.shown_rs_weekly({"export_rs": 0.0, "rs_weekly": 2.0}) == 0.0
      and sa.shown_rs_weekly({"export_rs": None, "rs_weekly": -1.5}) == -1.5
      and sa.shown_rs_weekly({}) is None, "D2: the export's RS where present (0.0 counts), else the computed one")

# --- D3 ---------------------------------------------------------------------------------------------------
stage = {"tickers": {"ACME.NS": {"stage": "S2 Advancing", "export_rs": 4.3, "wrap_cheat": "Yes",
                                 "wrap_pead_drift": "Strong negative", "pead": "Strong", "uploaded": "2026-12-19"}}}
rows = sa.apply_stage_to_rows([{"ticker": "ACME.NS", "rs_weekly": -0.2, "last_close": 100.0, "ema10": 98.0},
                               {"ticker": "QUX", "rs_weekly": 3.0, "last_close": 20.0, "ema10": 21.0}], stage)
acme, qux = rows
check(acme["rs_weekly"] == -0.2 and acme["export_rs"] == 4.3,
      "D3: the row keeps the computed RS-W (Trend, Conviction, alerts) and carries the export's beside it")
rule = [{"metric_a": "rs_weekly", "operator": ">", "compare_type": "value", "value": "0"}]
check(not filters.passes_filter_chain(acme, rule) and filters.passes_filter_chain(qux, rule),
      "D3: an RS-W filter or alert reads the computed figure (owner: signals unchanged)")
check(acme["export_fast"] == -2.0 and qux["export_fast"] == 5.0 and qux["wrap_cheat"] is None,
      "D3: every row gets the EMA-gap fallback, covered or not; a stock with no upload has no cheat entry")

# --- D4 ---------------------------------------------------------------------------------------------------
pub = ma.public_metrics(acme)
check(pub["rs_weekly"] == 4.3 and acme["rs_weekly"] == -0.2, "D4: the published RS-W is the export's; the row is untouched")
check(not any(k in pub for k in sa.REPLACED_KEYS) and pub["wrap_pead_drift"] == "Strong negative"
      and pub["wrap_cheat"] == "Yes", "D4: CE / PEAD / the export's RS are not published under their own names")
pq = ma.public_metrics(qux)
check(pq["rs_weekly"] == 3.0 and pq["export_fast"] == 5.0, "D4: a stock with no upload publishes the computed RS and gaps")
plain = ma.public_metrics({"ticker": "ZZ", "last_close": 7.0, "market_cap": 1000})
check("rs_weekly" not in plain and plain["last_close"] == 7.0 and plain["market_cap"] == 1000,
      "D4: a row with no RS publishes none; the screener's close and market cap are its own")
check(not any(f in ma.PUBLIC_FIELDS for f in sa.REPLACED_KEYS) and "rs_weekly" in ma.PUBLIC_FIELDS,
      "D4: the whitelist has RS-W, not the replaced fields")

print(f"\n{PASSES} passed")
print(f"FAILURES: {FAILURES}")
sys.exit(1 if FAILURES else 0)
