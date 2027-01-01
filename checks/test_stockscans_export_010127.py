"""The weekly upload of 2027-01-01: the TradingView + StockScans export, with no TheWrap column (owner: "only this will
provide as upload").

  N1  every column is read from its header: the Stage cell ("S3 - S2 (Established 10P)" = the stage before, the stage
      now, a confidence word, the weeks in it), MOM, AvgVol, CE, PEAD, the scans, results, management and targets
  N2  its words become the ones the columns already use (Strong momentum is Accelerating, "Mod" drift is Moderate, the
      volume word loses its figure); one outside the lists is kept as typed and named by the file's own header
  N3  a Stage the indicator could not place is Unknown, a cell that is not a Stage is counted; both are Pending
  N4  the preview names a column this file should have and lacks, never a TheWrap one
  N5  importing it clears what TheWrap filled, for every stored stock, and the Wrap scan names; the sector, industry
      and board stay; a TheWrap file still reads, and brings its columns back
  N6  the Stage cell shows the weeks for every stage, its hover the stage before; Claude chat gets both
  N7  a column no stock has a value for is found, and a saved layout keeps its place for it
  N8  the Filters menu: no Wrap scan and no empty column; the week count says what it counts
  N9  Sentiment stops counting a Wrap scan once it is cleared
  N10 the app: preview, import, then a table without the empty columns and a saved layout that still holds them

Offline: no data files, no network (the render uses a throwaway copy of the repo and a synthetic snapshot).
"""

import csv
import io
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

fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


APP = tempfile.mkdtemp(prefix="stockscans_export_")
shutil.rmtree(APP)
shutil.copytree(REPO, APP, ignore=shutil.ignore_patterns(
    ".git", "*.json", ".env", "__pycache__", "data", "checks", "docs",
    ".claude", ".agents", ".github", ".devcontainer"))
os.chdir(APP)
sys.path.insert(0, APP)
for k in ("DATA_REPO_TOKEN", "GITHUB_TOKEN", "DISCORD_WEBHOOK_URL", "GEMINI_API_KEY",
          "AUTH_USERNAME", "AUTH_PASSWORD"):
    os.environ[k] = ""
os.environ["SKIP_GITHUB_PULL"] = "1"
TICKERS = ["ACME", "ZED", "QUX", "OLDCO"]
GROUPS = {"strength": ["Scan Up"], "flow_buy": ["Scan Alpha"], "bearish": []}
# What last week's TheWrap upload left: a full Stage 2 row, and a stock the new file does not list.
WRAP_ROW = {"stage": "S2 Advancing", "stage_weeks": 40, "stage_mom": "Accelerating", "cheat_entry": "No",
            "pead": "Weak negative", "stage_vol": "Rising", "scans": None, "scan_count": None,
            "curr_result": "Strong", "curr_mgmt": None, "wrap_scans": ["Scan Alpha"], "wrap_match_count": 1,
            "wrap_extra_scans": ["Extra One"], "wrap_extra_count": 1, "wrap_warnings": [], "wrap_warning_count": 0,
            "wrap_s2_status": "Resumed", "wrap_s2_start": "2026-03-06", "wrap_s2_return": 31.5, "wrap_rs_rank": 91.0,
            "wrap_rs_band": "Elite", "wrap_rs_trend": "Rising", "wrap_sector": "Healthcare", "wrap_industry": "Pharma",
            "wrap_result_date": "2026-11-04", "wrap_delivery_pct": 45.5, "wrap_asm": None, "wrap_days_flagged": None,
            "wrap_board": "Main board", "uploaded": "2026-12-24"}
OLD = {"meta": {"uploaded_at": "2026-12-24T12:00:00Z", "source": "wrap.csv", "tickers_updated": 2,
                "wrap_scan_names": ["Scan Alpha", "Scan Beta"]},
       "tickers": {"ACME": dict(WRAP_ROW), "OLDCO": dict(WRAP_ROW)}}
json.dump({"wl1": {"label": "List 1", "benchmark": "SPY"}}, open("markets.json", "w"))
json.dump({"wl1": TICKERS}, open("watchlist.json", "w"))
json.dump({"all_invested": ["wl1"], "all_watchlist": ["wl1"]}, open("watchlist_groups.json", "w"))
json.dump({t: {"index": "S&P 500", "benchmark": "SPY"} for t in TICKERS}, open("ticker_index.json", "w"))
json.dump(OLD, open("stage_analysis.json", "w"))

import numpy as np
import pandas as pd
import yfinance as yf

DATES = pd.bdate_range(end="2026-10-16", periods=400)


def _series(symbol):
    rng = np.random.default_rng(zlib.crc32(symbol.encode()))
    close = 100 * np.exp(np.cumsum(rng.normal(0.0004, 0.02, len(DATES))))
    return pd.DataFrame({"Open": close * 0.995, "High": close * 1.01, "Low": close * 0.99,
                         "Close": close, "Volume": rng.integers(100_000, 5_000_000, len(DATES))},
                        index=DATES)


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

import stock_data as sd

_settings = sd.load_settings()
_, _as_of, _per_market = sd.fetch_all_markets(settings=_settings)
sd.save_data_snapshot(_as_of, _per_market, settings=_settings)
check(sd.snapshot_is_usable(sd.load_data_snapshot(), sd.load_watchlists(), _settings),
      "fixture: the synthetic snapshot is usable (no live fetch during the render)")

import column_layout as cl  # noqa: E402
import expert_views as ev  # noqa: E402
import filters  # noqa: E402
import glossary  # noqa: E402
import market_api  # noqa: E402
import market_lookup  # noqa: E402
import quick_filters as qf  # noqa: E402
import stage_analysis as sa  # noqa: E402
sys.path.insert(0, str(REPO / "checks"))
import wrap_export_fixture as wx  # noqa: E402

HEADER = ["Ticker", "Exchange", "Watchlists", "Close", "Stage", "RS", "Benchmark", "MOM", "AvgVol", "MCap", "Fast",
          "Med", "Slow", "Beta", "Bal", "CE", "PEAD", "Scans", "Scan Count", "Curr Mgmt Sentiment", "Curr Results",
          "Prev Mgmt Sentiment", "Prev Results", "Target Avg", "Target Median", "Target Min", "Target Max", "Analysts",
          "Target Upside %"]
UP, DOWN = "\u2191", "\u2193"
DEFAULTS = {"Exchange": "NSE", "Watchlists": "wl_a", "Close": "1,000.00", "Stage": "S3 - S2 (Established 10P)",
            "RS": "+12.1", "Benchmark": "INDEX", "MOM": f"Strong {UP}", "AvgVol": "166.5Cr Drying Up", "MCap": "9,999Cr",
            "Fast": "+1.0%", "Med": "+2.0%", "Slow": "+3.0%", "Beta": "1.00 Medium", "Bal": "", "CE": "Yes", "PEAD": "Mod",
            "Scans": "Scan Up, Scan Other", "Scan Count": "2", "Curr Mgmt Sentiment": "Bullish",
            "Curr Results": "Excellent", "Prev Mgmt Sentiment": "Neutral", "Prev Results": "pending",
            "Target Avg": "1,200.50", "Target Median": "1,190", "Target Min": "900", "Target Max": "1,500",
            "Analysts": "12", "Target Upside %": "+20.1%"}
US = {"Exchange": "NASDAQ", "Scans": "", "Scan Count": ""}


def row(ticker, cells=None, **kw):
    return {"Ticker": ticker, **DEFAULTS, **(cells or {}), **kw}


def export(rows, header=HEADER):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    for r in rows:
        w.writerow([r.get(h, "") for h in header])
    return buf.getvalue()


def parse(rows, header=HEADER):
    """(records, report), or ({}, {}) with a failed check when the file is refused."""
    try:
        return sa.parse_stage_csv(export(rows, header))
    except ValueError as e:
        check(False, f"the file is refused: {e}")
        return {}, {}


def one(**cells):
    """The fields read from one NSE row with these cells changed."""
    return parse([row("ACME", cells)])[0].get(("ACME", "NSE"), {})


# --- N1 every column ---------------------------------------------------------------------------------------------
recs, rep = parse([row("ACME"), row("ZED", US, Stage="S2 - S4 (New 2P)", PEAD="No", CE="No"),
                   row("NOSCAN", Scans="", **{"Scan Count": "0"})])
want = {"stage": "S2 Advancing", "stage_prev": "S3 Distribution", "weeks_in_stage": 10, "stage_mom": "Accelerating",
        "cheat_entry": "Yes", "pead": "Moderate", "stage_vol": "Drying Up", "scans": ["Scan Up", "Scan Other"],
        "scan_count": 2, "curr_mgmt": "Bullish", "curr_result": "Excellent", "prev_mgmt": "Neutral",
        "prev_result": "Pending", "target_avg": 1200.5, "target_median": 1190.0, "target_min": 900.0,
        "target_max": 1500.0, "analysts": 12, "target_upside": 20.1}
acme = recs.get(("ACME", "NSE"), {})
wrong = {f: (acme.get(f), v) for f, v in want.items() if acme.get(f) != v}
check(not wrong, f"N1: every column of a full row is read ({wrong})")
zed = recs.get(("ZED", "OTHER"), {})
check((zed.get("stage"), zed.get("stage_prev"), zed.get("weeks_in_stage")) == ("S4 Decline", "S2 Advancing", 2)
      and zed.get("scans") is None and zed.get("scan_count") is None and "scan_count" in zed,
      "N1: a US row has its Stage, and no scan count (blank, never 0)")
check(recs.get(("NOSCAN", "NSE"), {}).get("scan_count") == 0, "N1: an Indian row that passed no scan is 0")
check(acme.get("stage_weeks", "absent") is None, "N1: the Stage 2 run's week count is TheWrap's: never filled from this file")
check(rep.get("rows") == 3 and rep.get("bad_stage") == 0 and rep.get("bad_values") == {}, f"N1: nothing is reported as unreadable ({rep})")

# --- N2 the words --------------------------------------------------------------------------------------------------
mom = {c: one(MOM=c).get("stage_mom") for c in (f"Strong {UP}", f"Recovering {UP}", f"Weakening {DOWN}", f"Weak {DOWN}", "Weak", "")}
check(list(mom.values()) == ["Accelerating", "Recovering", "Losing momentum", "Declining", "Declining", None],
      f"N2: momentum in the column's own words ({mom})")
pead = {c: one(PEAD=c).get("pead") for c in ("Strong", "Mod", "Weak", "No", "")}
check(list(pead.values()) == ["Strong", "Moderate", "Weak", None, None], f"N2: the drift; No is no drift ({pead})")
vol = {c: one(AvgVol=c).get("stage_vol") for c in ("4.62B Declining", "18.96L Drying Up", f"66.97Cr Explosive {UP}{UP}", "3.1M Rising", "Stable", "")}
check(list(vol.values()) == ["Declining", "Drying Up", "Explosive", "Rising", "Stable", None], f"N2: the volume word, without its figure ({vol})")
r2, rep2 = parse([row("ACME", MOM=f"Sideways {UP}", PEAD="Huge", AvgVol="2Cr Churning", CE="Maybe")])
odd = r2.get(("ACME", "NSE"), {})
check((odd.get("stage_mom"), odd.get("pead"), odd.get("stage_vol"), odd.get("cheat_entry")) == ("Sideways", "Huge", "Churning", "Maybe"),
      f"N2: a word outside the list is kept as typed ({odd.get('stage_mom')}, {odd.get('pead')}, {odd.get('stage_vol')}, {odd.get('cheat_entry')})")
check(set(rep2.get("bad_values") or {}) == {"MOM", "PEAD", "AvgVol", "CE"}, f"N2: ...and named by the file's own header ({rep2.get('bad_values')})")

# --- N3 a Stage that cannot be read -----------------------------------------------------------------------------------
new = one(Stage="S? - S? (Mature 0P)")
check((new.get("stage"), new.get("stage_prev"), new.get("weeks_in_stage")) == ("Unknown", None, None),
      f"N3: too little history is Unknown, with no weeks ({new.get('stage')}, {new.get('weeks_in_stage')})")
first = one(Stage="S? - S4 (Mature 6P)")
check((first.get("stage"), first.get("stage_prev"), first.get("weeks_in_stage")) == ("S4 Decline", None, 6), "N3: a stage with an unknown one before it")
r3, rep3 = parse([row("ACME", Stage="advancing"), row("ZED", US, Stage="")])
check(r3.get(("ACME", "NSE"), {}).get("stage", "absent") is None and rep3.get("bad_stage") == 1
      and rep3.get("bad_values", {}).get("Stage") == ["advancing"] and r3.get(("ZED", "OTHER"), {}).get("stage", "absent") is None,
      f"N3: a cell that is not a Stage is counted and named; a blank one is only blank ({rep3.get('bad_stage')}, {rep3.get('bad_values')})")
for s in (None, "Unknown"):
    v = ev.expert_take_for_row({"stage": s, "ta_rules": "Maintain/Add", "last_close": 10.0, "ema10": 9.9}, {})["label"]
    check(v == "Pending", f"N3: Expert Take is Pending on a Stage of {s} ({v})")

# --- N4 the preview's notice ---------------------------------------------------------------------------------------
def notice(rows, header=HEADER):
    return sa.column_notice(parse(rows, header)[1])


check(notice([row("ACME"), row("ZED", US)]) == "", f"N4: a full file says nothing ({notice([row('ACME'), row('ZED', US)])!r})")
n = notice([row("ACME")], [h for h in HEADER if h not in ("PEAD", "Curr Results")])
check("PEAD" in n and "Curr Results" in n and "missing" in n and "wrap" not in n.lower(), f"N4: a dropped column is named, no TheWrap one is ({n!r})")
n = notice([row("ACME", AvgVol=""), row("ZED", US, AvgVol="")])
check("AvgVol" in n and "empty" in n, f"N4: so is one that arrives empty ({n!r})")
check(notice([row("ZED", US)]) == "", "N4: a file of US stocks has no scans, and that is normal")
try:
    sa.parse_stage_csv("Name,Price\nACME,10\n")
    check(False, "N4: an unrelated file is refused")
except ValueError as e:
    check("Stage" in str(e) and "Ticker" in str(e) and "earlier" not in str(e), f"N4: an unrelated file is refused, naming what is needed ({e})")

# --- N5 the import ------------------------------------------------------------------------------------------------
NOW = datetime(2027, 1, 1, 15, tzinfo=timezone.utc)
recs, rep = parse([row("ACME", US), row("ZED", US, Stage="S2 - S4 (New 2P)")])
matched, _un, _miss = sa.match_to_universe(recs, TICKERS)


def merge(existing, matched, report, name="new.csv"):
    return sa.merge_upload(existing, matched, name, now=NOW, wrap_names=report.get("wrap_scan_names"),
                           clear_wrap=not report.get("has_wrap"))


KEPT = {"wrap_sector": "Healthcare", "wrap_industry": "Pharma", "wrap_board": "Main board"}
try:
    after = merge(json.loads(json.dumps(OLD)), matched, rep)
except TypeError as e:
    check(False, f"N5: merge_upload takes clear_wrap ({e})")
    after = {"meta": {}, "tickers": {}}
a, o, z = (after["tickers"].get(t, {}) for t in ("ACME", "OLDCO", "ZED"))
WRAP = [f for f in sa.ROW_FIELDS if f.startswith("wrap_")] + ["stage_weeks"]
left = {t: [f for f in WRAP if e.get(f) is not None and f not in KEPT] for t, e in (("ACME", a), ("OLDCO", o), ("ZED", z))}
check(a and o and not any(left.values()), f"N5: nothing TheWrap filled is left, in the file or not ({left})")
check(all(a.get(f) == v and o.get(f) == v for f, v in KEPT.items()), f"N5: sector, industry and board stay ({[a.get(f) for f in KEPT]})")
check(all(z.get(f) is None for f in KEPT), "N5: a stock with none stored has none")
check(a.get("stage_mom") == "Accelerating" and a.get("weeks_in_stage") == 10 and a.get("uploaded") == "2027-01-01",
      "N5: the stock in the file has the new values")
check(o.get("stage") == "S2 Advancing" and o.get("stage_mom") == "Accelerating" and o.get("uploaded") == "2026-12-24",
      "N5: a stock not in the file keeps its Stage and its date")
check("wrap_scan_names" not in after["meta"] and sa.wrap_scan_names(after) == [], f"N5: no Wrap scan is offered any more ({after['meta']})")
check(after["meta"].get("source") == "new.csv" and after["meta"].get("tickers_updated") == 2, "N5: the meta names the new file")
wrecs, wrep = sa.parse_stage_csv(wx.export_csv([wx.row("ACME", "NASDAQ", cells={"Scan Beta": wx.TICK, "Scan Alpha": wx.TICK,
                                 "Wrap Match Count": "2", "wrap_combined_scans": "Scan Alpha, Scan Beta"}, wrap_sector="Energy")]))
check(wrep.get("has_wrap") is True and rep.get("has_wrap") is False, "N5: the report says which of the two files it is")
back = merge(after, sa.match_to_universe(wrecs, TICKERS)[0], wrep) if after["tickers"] else {"meta": {}, "tickers": {"ACME": {}}}
b = back["tickers"]["ACME"]
check(b.get("wrap_rs_band") == "Strong" and b.get("wrap_sector") == "Energy" and b.get("stage_weeks") == 14
      and "Scan Beta" in (back["meta"].get("wrap_scan_names") or []), "N5: a TheWrap file still reads, and its columns are back")

# --- N6 what the cell, the hover and Claude chat say --------------------------------------------------------------------
lab = [sa.stage_label(e) for e in ({"stage": "S2 Advancing", "weeks_in_stage": 9}, {"stage": "S4 Decline", "weeks_in_stage": 12},
                                   {"stage": "S2 Advancing", "stage_weeks": 14}, {"stage": "S4 Decline"}, {"stage": "Unknown"}, {})]
check(lab == ["S2 Advancing \u00b7 9w", "S4 Decline \u00b7 12w", "S2 Advancing \u00b7 14w", "S4 Decline", "Unknown", "\u2014"],
      f"N6: the weeks show for every stage ({lab})")
tip = glossary.stage_tooltip({"stage": "S4 Decline", "stage_prev": "S3 Distribution", "weeks_in_stage": 12, "stage_uploaded": "2027-01-01"})
check("In this stage for 12 weeks" in tip and "S3 Distribution" in tip and "Uploaded: 2027-01-01" in tip and "Stage 2" not in tip,
      f"N6: the hover gives the weeks and the stage before ({tip!r})")
tip = glossary.stage_tooltip({"stage": "S4 Decline", "stage_prev": None, "weeks_in_stage": 1, "stage_uploaded": "2027-01-01"})
check("for 1 week" in tip and "1 weeks" not in tip and "None" not in tip and "before" not in tip.lower(), f"N6: one week, no stage before ({tip!r})")
group = {f: d for f, _l, _u, d in market_api.METRIC_GROUPS["stage"][1]}
check({"weeks_in_stage", "stage_prev"} <= set(group) and {"weeks_in_stage", "stage_prev"} <= set(market_lookup.STAGE_FIELDS),
      "N6: Claude chat gets the weeks and the stage before, and a live recompute keeps them")
rows = [{"ticker": "ACME", "last_close": 1000.0}]
sa.apply_stage_to_rows(rows, after)
check(rows[0].get("weeks_in_stage") == 10 and rows[0].get("stage_prev") == "S3 Distribution" and rows[0].get("wrap_sector") == "Healthcare"
      and rows[0].get("wrap_scans") is None, "N6: the row carries them, and a cleared field is None")
settings = dict(sd.DEFAULT_SETTINGS)
defs = glossary.column_definitions(settings, glossary.ema_col_labels(settings))
check("every stage" in defs.get("Stage", "").lower() and len(defs.get("Stage Weeks", "")) > 30, "N6: the glossary explains the weeks")
check(dict(sa.COLUMN_DEFS).get("weeks_in_stage") == "Stage Weeks" and "Stage Weeks" in sa.DEFAULT_HIDDEN_LABELS,
      "N6: Stage Weeks is a column to filter on, hidden because the Stage cell shows it")
ctx = str(ev._decide({"stage": "S2 Advancing", "weeks_in_stage": 9, "ta_rules": "Maintain/Add", "last_close": 101.0, "ema10": 100.0}, "Neutral"))
check("In S2 for 9w" in ctx, f"N6: Expert Take's hover has the weeks as context ({ctx})")

# --- N7 columns with nothing in them ---------------------------------------------------------------------------------
unused = getattr(sa, "unused_columns", lambda d: None)
cols = {k for k, _l in sa.COLUMN_DEFS}
u_old, u_new = unused(OLD), unused(after)
check(u_old is not None and not u_old & {"wrap_scans", "wrap_rs_band", "wrap_sector", "stage_weeks", "wrap_warning_count"}
      and {"wrap_asm", "wrap_days_flagged", "weeks_in_stage"} <= u_old, f"N7: before the import only what no stock has is unused ({u_old})")
check(u_new is not None and u_new == ({k for k in cols if k.startswith("wrap_")} | {"stage_weeks"}) - set(KEPT),
      f"N7: after it, every TheWrap column but the three kept ({u_new})")
check(u_new is not None and not u_new & {"stage", "pead", "scans", "target_avg", "strength_scans", "weeks_in_stage"}, "N7: a column of this file is never unused")
park = getattr(cl, "with_parked", None)
saved = ["a", "w1", "b", "c", "w2", "w3", "d"]
P = {"w1", "w2", "w3"}
got = [park(s, saved, P) if park else None for s in (["a", "b", "c", "d"], ["d", "a", "b", "c"], ["a", "c", "d"], ["a", "b", "c", "d", "e"], [])]
check(got[0] == saved, f"N7: nothing changed, the saved layout is as it was ({got[0]})")
check(got[1] == ["d", "a", "w1", "b", "c", "w2", "w3"], f"N7: a move keeps each empty column behind its neighbour ({got[1]})")
check(got[2] == ["a", "w1", "c", "w2", "w3", "d"] and got[3] == saved + ["e"] and got[4] == ["w1", "w2", "w3"],
      f"N7: a column hidden or added leaves the empty ones in place ({got[2:]})")

# --- N8 the Filters menu ------------------------------------------------------------------------------------------------
metrics = {l: k for l, k in sd.get_filterable_metrics().items() if k not in (u_new or ())}
menu = qf.column_choices(metrics, sa.wrap_scan_names(after))
labels = [lbl for lbl, _k, _key in menu]
check(not any("wrap" in lbl.lower() or lbl.startswith("S2 ") for lbl in labels), f"N8: no Wrap scan, no empty column ({[l for l in labels if 'rap' in l or l.startswith('S2 ')]})")
check(("Stage Weeks (weeks in the current stage)", "num", "weeks_in_stage") in menu, f"N8: the week count says what it counts ({[l for l in labels if 'eeks' in l]})")
spec, _err = qf.make_num("Stage Weeks", "weeks_in_stage", "<=", "4")
check(filters.passes_filter({"weeks_in_stage": 3}, {"metric_a": "weeks_in_stage", "operator": "<=", "compare_type": "value", "value": 4})
      and not filters.passes_filter({"weeks_in_stage": None}, {"metric_a": "weeks_in_stage", "operator": "<=", "compare_type": "value", "value": 4}),
      "N8: weeks compare as a number, and a stock with none never matches")

# --- N9 Sentiment ------------------------------------------------------------------------------------------------------
def points(stage):
    r = [{"ticker": "ACME", "last_close": 1000.0}]
    sd.apply_view_fields_to_rows(r, stage=stage, scan_groups=GROUPS)
    return (r[0].get("sentiment_detail") or {}).get("drivers") or []


check("Ownership" in str(points(OLD)) and "Ownership" not in str(points(after)),
      f"N9: an ownership scan only TheWrap had stops counting ({points(OLD)} -> {points(after)})")

# --- N10 the app -----------------------------------------------------------------------------------------------------------
import breadth_charts  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

breadth_charts.is_mobile = lambda ua: False
FLAGS = {cl.LAYOUT_FLAG: True, "stage_columns_added": True, "stage_vol_added": True, "stage_export_columns_added": True,
         "analyst_target_columns_added": True, "strength_scans_added": True, "conviction_added": True,
         "thesis_122026_added": True}
SAVED = ["expert_take", "conviction", "fundamentals", "stage", "wrap_s2_status", "stage_mom", "wrap_rs_band", "pead",
         "wrap_scans", "target_avg", "wrap_sector", "wrap_industry", "wrap_board"]
json.dump({"order": SAVED, **FLAGS}, open("column_prefs.json", "w"))
json.dump({**sd.load_settings(), "show_fundamental_columns": True}, open("settings.json", "w"))


def render():
    at = AppTest.from_file(os.path.join(APP, "app.py"), default_timeout=600)
    at.session_state["authenticated"] = True
    return at


def run(at, label):
    at.run()
    errors = [str(e.value)[:300] for e in at.exception] + [e.value[:300] for e in at.error]
    if errors:
        check(False, f"{label}: {errors}")
        return False
    return True


def table(at):
    html = next(b.value for b in at.markdown if "<table" in b.value)
    return html, [re.sub(r"<[^>]+>", "", h).split(" \u24d8")[0].strip() for h in re.findall(r"<th[^>]*>(.*?)</th>", html, re.S)]


def stage_cell(html, ticker, heads):
    r = next(r for r in re.findall(r"<tr>(.*?)</tr>", html, re.S) if re.search(rf">{ticker}<", r))
    return re.findall(r"<td[^>]*>(.*?)</td>", r, re.S)[heads.index("Stage")]


at = render()
if run(at, "render before the import"):
    heads = table(at)[1]
    check({"S2 Status", "Wrap RS Band", "Wrap Scans", "Sector"} <= set(heads), f"N10: before the import the columns show ({heads})")
    up = next(u for u in at.file_uploader if (u.key or "").startswith("stage_upload_"))
    body = export([row("ACME", US), row("ZED", US, Stage="S2 - S4 (New 2P)"), row("QUX", US, Stage="S? - S? (Mature 0P)")])
    up.set_value(("new.csv", body.encode(), "text/csv"))
    if run(at, "preview"):
        said = " ".join(c.value for c in at.sidebar.caption)
        warned = [w.value for w in at.sidebar.warning]
        check("**3**" in " ".join(m.value for m in at.sidebar.markdown), "N10: the preview counts the matched stocks")
        check("TheWrap" in said and "clear" in said.lower() and "ector" in said, f"N10: ...says what importing clears and keeps ({said[-400:]})")
        check(not any("missing" in w for w in warned), f"N10: ...and does not call TheWrap's columns missing ({warned})")
        check("1 matched ticker(s) have no Stage" in said, "N10: ...and counts the stock the indicator could not place")
        at.button(key="stage_upload_import").click()
        if run(at, "import"):
            html, heads = table(at)
            check(not {"S2 Status", "Wrap RS Band", "Wrap Scans"} & set(heads) and {"Sector", "Industry", "Board", "Stage Mom", "PEAD"} <= set(heads),
                  f"N10: the empty columns are gone from the table, the three kept ones are not ({heads})")
            check("S4 Decline \u00b7 2w" in stage_cell(html, "ZED", heads) and "S2 Advancing" in stage_cell(html, "ZED", heads),
                  "N10: a Stage 4 cell shows its weeks, and the stage before on hover")
            order = json.load(open("column_prefs.json"))["order"]
            check([k for k in order if k.startswith("wrap_")] == [k for k in SAVED if k.startswith("wrap_")],
                  f"N10: the saved layout still holds their places ({order})")
            picker = next(m for m in at.sidebar.multiselect if m.label == "Columns to show")
            check("Wrap Scans" not in picker.options and "Wrap Scans" not in picker.value and "Sector" in picker.value, "N10: the picker does not offer an empty column")
            picker.set_value([v for v in picker.value if v != "PEAD"])
            if run(at, "hide a column"):
                order = json.load(open("column_prefs.json"))["order"]
                check("pead" not in order and {"wrap_s2_status", "wrap_rs_band", "wrap_scans"} <= set(order)
                      and order.index("wrap_rs_band") == order.index("stage_mom") + 1, f"N10: hiding a column leaves their places alone ({order})")
            menus = [o for s in at.selectbox for o in s.options if "Wrap" in str(o)]
            filt = [s for s in at.selectbox if (s.key or "").startswith("qf_col")]
            check(filt and not [o for s in filt for o in s.options if "Wrap" in str(o)], f"N10: the Filters box offers no Wrap column or scan ({len(filt)} menus)")

shutil.rmtree(APP, ignore_errors=True)
print(f"FAILURES: {fails}")
sys.exit(1 if fails else 0)
