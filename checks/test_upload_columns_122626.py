"""The Stage Analysis upload reads scan names with a comma in them, says when a column is missing or empty, and no longer
has the signal-count columns (owner, 2026-12-26).

wrap_combined_scans joins a stock's scan names with ", ", and three of the export's names carry a comma themselves. Read
by comma alone, each became two scans that do not exist: extra names in the cell, extra Yes / No filters, and a "list and
ticks disagree" warning on every such row. The tick columns' headers are the real names. And a column that arrived empty
(the signal counts, for two uploads) blanked its stored values with no message. Fixtures use invented names.

  C1  a name with a comma stays one name: in the row, in the meta's list, no disagreement counted; a scan that is
      itself a part of a longer name is kept beside it; case and spacing ignored; a name no header has is kept
  C2  the notice: nothing for a full file; a missing column and an all-empty one are named; a scan nobody matched, an
      empty list whose counts are there, India-only columns in a US-only file and Stage 2 run columns with no Stage 2
      stock are not; a file with no rows says nothing about emptiness
  C3  Wrap Bullish / Bearish / Net are gone from the rows, the table, the filters, the glossary, the agreed layout and
      what is published; their headers are still known, so an empty one is never taken for a scan
  C5  a stock the file lists under both Indian exchanges, held under one: its own row is imported, and the box says the
      other was skipped instead of calling it a stock on none of the watchlists; the file carrying only the other
      listing is a warning, as the held one is then not updated; a US symbol is never paired with an Indian one
  C4  the upload box itself (rendered, a real file through the uploader): the warning shows, the import stores the
      right names, and a saved layout that still lists Wrap Net renders without it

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

fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


APP = tempfile.mkdtemp(prefix="upload_columns_")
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
TICKERS = ["ACME", "ZED", "QUX"]
json.dump({"wl1": {"label": "List 1", "benchmark": "SPY"}}, open("markets.json", "w"))
json.dump({"wl1": TICKERS}, open("watchlist.json", "w"))
json.dump({"all_invested": ["wl1"], "all_watchlist": ["wl1"]}, open("watchlist_groups.json", "w"))
json.dump({t: {"index": "S&P 500", "benchmark": "SPY"} for t in TICKERS}, open("ticker_index.json", "w"))
json.dump({"meta": {"uploaded_at": "2026-12-19T12:00:00Z", "source": "all.csv"},
           "tickers": {"ACME": {"stage": "S2 Advancing", "wrap_scans": ["Scan Beta"], "wrap_net": 8,
                                "uploaded": "2026-12-19"}}}, open("stage_analysis.json", "w"))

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

import breadth_charts
from streamlit.testing.v1 import AppTest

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



import glossary  # noqa: E402
import column_layout as cl  # noqa: E402
import market_api  # noqa: E402
import market_lookup  # noqa: E402
import stage_analysis as sa  # noqa: E402
sys.path.insert(0, str(REPO / "checks"))
import wrap_export_fixture as wx  # noqa: E402

T = wx.TICK
# PART is last: unticked, a column outside the ticked run is not taken for a scan (test_wrap_scans W1).
COMMA_A, COMMA_B, PLAIN, PART = "Near the top, strong lead", "Cheap now, still growing", "Scan Beta", "Strong lead"
SCANS = [COMMA_A, COMMA_B, PLAIN, PART]
HEADER = []
for h in wx.HEADER:
    if h == wx.SCANS[0]:
        HEADER += SCANS
    elif h not in wx.SCANS:
        HEADER.append(h)


def scanned(ticker, exchange, names, listed=None, **kw):
    """A row that ticks `names`; its combined list is `listed`, else the names joined as the export joins them."""
    return wx.row(ticker, exchange, cells={**{n: T for n in names}, "Wrap Match Count": str(len(names)),
                                           "wrap_combined_scans": ", ".join(names) if listed is None else listed},
                  **{"stockscans_scans": "SS One", "stockscans_scan_count": "1", "Target Avg": "120",
                     "wrap_pead_drift": "Weak", **kw})


def full(cell_rows):
    """The rows with every target column filled, so a notice is only about what the check takes away."""
    return [{**r, "Target Median": "120", "Target Min": "100", "Target Max": "140", "Analysts": "4",
             "Target Upside %": "+5.0%"} for r in cell_rows]


# --- C1 a comma inside a name --------------------------------------------------------------------------------
recs, rep = sa.parse_stage_csv(wx.export_csv([
    scanned("ACME", "NSE", [COMMA_A, PLAIN, COMMA_B]),
    scanned("ZED", "BSE", [COMMA_A, PART]),
    scanned("QUX", "NASDAQ", [COMMA_B], listed="cheap now,  Still Growing"),
    scanned("ODD", "NSE", [PLAIN], listed="Scan Beta, Unheard Of"),
], header=HEADER))
got = {k[0]: v["wrap_scans"] for k, v in recs.items()}
check(got["ACME"] == [COMMA_A, PLAIN, COMMA_B], f"C1: a name with a comma stays one name ({got['ACME']})")
check(got["ZED"] == [COMMA_A, PART], f"C1: a scan that is also part of a longer name is kept beside it ({got['ZED']})")
check(got["QUX"] == [COMMA_B], f"C1: matched whatever its case and spacing, spelt as the header ({got['QUX']})")
check(got["ODD"] == [PLAIN, "Unheard Of"], f"C1: a listed name no header has is kept ({got['ODD']})")
check(rep["wrap_scan_names"] == SCANS + ["Unheard Of"], f"C1: the filter menu's names are the headers' ({rep['wrap_scan_names']})")
check(rep["wrap_mismatch"] == 1, f"C1: only the row that really disagrees is counted ({rep['wrap_mismatch']})")
check(all(v["wrap_match_count"] == n for v, n in zip(recs.values(), (3, 2, 1, 1))), "C1: the match counts are the export's")

# --- C2 the notice -------------------------------------------------------------------------------------------
FULL = full([scanned("ACME", "NSE", [PLAIN], wrap_extra_scans="Extra A", wrap_extra_count="1"),
             scanned("ZED", "NASDAQ", [COMMA_A], wrap_stage="4")])


def notice(rows, header=HEADER):
    return sa.column_notice(sa.parse_stage_csv(wx.export_csv(rows, header=header))[1])


without = lambda *names: [h for h in HEADER if h not in names]
emptied = lambda *names: [{**r, **{n: "" for n in names}} for r in FULL]
check(notice(FULL) == "", f"C2: a full file says nothing (wrap_warnings is empty, its counts are 0) ({notice(FULL)!r})")
n = notice(FULL, without("wrap_rs_rank", "Curr Results"))
check("Curr Results" in n and "wrap_rs_rank" in n and "missing" in n.lower(), f"C2: a missing column is named ({n!r})")
n = notice(emptied("wrap_sector"))
check("wrap_sector" in n and "empty" in n.lower() and "missing" not in n.lower(), f"C2: an all-empty column is named ({n!r})")
check("wrap_sector" not in notice([FULL[0], {**FULL[1], "wrap_sector": ""}]), "C2: a column with one value is not empty")
check(COMMA_B not in notice(FULL) and PART not in notice(FULL), "C2: a scan nobody matched is not a missing column")
n = notice(emptied("wrap_warning_count"))
check("wrap_warning_count" in n, f"C2: a list's count that arrived empty is named ({n!r})")
us_only = [{**FULL[1], "stockscans_scans": "", "stockscans_scan_count": "", "wrap_delivery_pct": "",
            "wrap_asm_esm_gsm": "", "wrap_board": ""}]
check(notice([{**us_only[0], "wrap_stage2_status": "none", "wrap_weeks_stage2": "", "wrap_stage2_run_start": "",
               "wrap_return_stage2_run": ""}]) == "",
      "C2: a US-only file with no Stage 2 stock is not missing the India-only or Stage 2 run columns")
check("wrap_weeks_stage2" in notice(emptied("wrap_weeks_stage2")), "C2: ...but a file with a Stage 2 stock is")
check("empty" not in sa.column_notice(sa.parse_stage_csv(wx.export_csv([], header=HEADER))[1]).lower(),
      "C2: a file with no rows says nothing about empty columns")

# --- C3 the signal counts are gone -----------------------------------------------------------------------------
GONE_KEYS, GONE_LABELS = {"wrap_bullish", "wrap_bearish", "wrap_net"}, {"Wrap Bullish", "Wrap Bearish", "Wrap Net"}
defs = glossary.column_definitions(dict(sd.DEFAULT_SETTINGS), glossary.ema_col_labels(dict(sd.DEFAULT_SETTINGS)))
stage_group = {f for f, *_ in dict(market_api.METRIC_GROUPS)["stage"][1]}
check(not GONE_KEYS & (set(sa.ROW_FIELDS) | {k for k, _l in sa.COLUMN_DEFS} | stage_group | set(market_lookup.STAGE_FIELDS)),
      "C3: not in a row, a column or what is published")
check(not GONE_LABELS & (set(defs) | set(cl.RECOMMENDED_LABELS) | cl.REPEAT_HIDDEN_LABELS
                         | set(sd.get_filterable_metrics(dict(sd.DEFAULT_SETTINGS)))),
      "C3: not in the glossary, the agreed layout, the hidden set or the filters")
signals = ["wrap_bullish", "wrap_bearish", "wrap_net"]
between = []
for h in HEADER:
    between.append(h)
    if h == COMMA_A:
        between += signals                      # empty, between ticked columns: where a quiet scan would sit
old = [{**r, **{s: "" for s in signals}} for r in FULL]
r_old, rep_old = sa.parse_stage_csv(wx.export_csv(old, header=between))
check(rep_old["wrap_scan_names"] == SCANS[:3] and sa.column_notice(rep_old) == "",
      f"C3: a file that still carries them empty reads as before, no scan and no notice made of them ({rep_old['wrap_scan_names']})")

# --- C4 the upload box -----------------------------------------------------------------------------------------
json.dump({"order": ["expert_take", "stage", "wrap_net", "wrap_scans"], cl.LAYOUT_FLAG: True,
           "stage_columns_added": True, "stage_vol_added": True, "stage_export_columns_added": True,
           "analyst_target_columns_added": True, "strength_scans_added": True, "conviction_added": True,
           "thesis_122026_added": True}, open("column_prefs.json", "w"))
at = render()
if run(at, "render"):
    heads = [re.sub(r"<[^>]+>", "", h).split(" \u24d8")[0].strip()
             for h in re.findall(r"<th[^>]*>(.*?)</th>", next(b.value for b in at.markdown if "<table" in b.value), re.S)]
    check("Wrap Scans" in heads and "Wrap Net" not in heads, f"C4: a saved layout with Wrap Net renders without it ({heads})")
    up = next(u for u in at.file_uploader if (u.key or "").startswith("stage_upload_"))
    body = wx.export_csv(full([scanned("ACME", "NASDAQ", [COMMA_A, PLAIN]), scanned("ZED", "NASDAQ", [COMMA_B])]),
                         header=without("wrap_rs_rank"))
    up.set_value(("export.csv", body.encode(), "text/csv"))
    if run(at, "preview"):
        warned = [w.value for w in at.sidebar.warning]
        check(any("wrap_rs_rank" in w for w in warned), f"C4: the preview warns about the missing column ({warned})")
        check(not any("disagree" in w for w in warned), "C4: ...and no longer says the list and the ticks disagree")
        at.button(key="stage_upload_import").click()
        if run(at, "import"):
            stored = json.load(open("stage_analysis.json"))
            check(stored["meta"]["wrap_scan_names"] == SCANS[:3] and stored["tickers"]["ACME"]["wrap_scans"] == [COMMA_A, PLAIN],
                  f"C4: the import stores the real names ({stored['meta'].get('wrap_scan_names')})")

# --- C5 both Indian listings in one file (owner, 2026-12-27) ----------------------------------------------------
def pair(records, universe):
    return sa.match_to_universe(records, universe)[:2] + sa.listing_notices(records, universe)


def listed(symbol, exchange, rank):
    return {**scanned(symbol, exchange, [PLAIN]), "wrap_rs_rank": rank}


both = sa.parse_stage_csv(wx.export_csv(full([listed("DUO", "BSE", "91"), listed("DUO", "NSE", "12"),
                                              listed("NOBODY", "NSE", "5")]), header=HEADER))[0]
m, un, skipped, warned = pair(both, ["DUO.BO", "ACME"])
check(list(m) == ["DUO.BO"] and m["DUO.BO"]["wrap_rs_rank"] == 91, f"C5: the held listing takes its own row ({m.get('DUO.BO', {}).get('wrap_rs_rank')})")
check(un == ["NOBODY"], f"C5: the other listing is not called a stock no watchlist holds ({un})")
check("DUO (NSE)" in skipped and "DUO.BO" in skipped and "NOBODY" not in skipped and warned == "",
      f"C5: ...the box says it was skipped and why ({skipped!r}, {warned!r})")
m, un, skipped, warned = pair(both, ["DUO.BO", "DUO.NS"])
check(set(m) == {"DUO.BO", "DUO.NS"} and (skipped, warned) == ("", ""), "C5: both listings held: both imported, nothing to say")
only = {k: v for k, v in both.items() if k != ("DUO", "BSE")}
m, un, skipped, warned = pair(only, ["DUO.BO", "ACME"])
check(m == {} and un == ["NOBODY"] and skipped == "" and "DUO.BO" in warned and "NSE" in warned,
      f"C5: only the other listing in the file: a warning that the held one is not updated ({warned!r})")
us = {("DUO", "OTHER"): {}}
check(pair(us, ["DUO.NS"])[1:] == (["DUO"], "", ""), "C5: a US symbol is not another listing of an Indian stock")

json.dump({"wl1": ["ACME", "ZED", "QUX", "DUO.BO"]}, open("watchlist.json", "w"))
at = render()
if run(at, "render with a BSE holding"):
    up = next(u for u in at.file_uploader if (u.key or "").startswith("stage_upload_"))
    up.set_value(("export.csv", wx.export_csv(full([listed("DUO", "BSE", "91"), listed("DUO", "NSE", "12")]),
                                              header=HEADER).encode(), "text/csv"))
    if run(at, "preview with both listings"):
        said = [c.value for c in at.sidebar.caption]
        check(any("DUO (NSE)" in c and "skipped" in c for c in said) and not any("none of your watchlists" in c for c in said),
              "C5: the upload box says it was skipped, and nothing about none of your watchlists")

shutil.rmtree(APP, ignore_errors=True)
print(f"FAILURES: {fails}")
sys.exit(1 if fails else 0)
