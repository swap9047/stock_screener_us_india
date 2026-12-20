"""The owner's column layout (2026-12-20, column_layout.py) and Wrap Net's hover.

  L1  reorder: the agreed labels first in their order, a label the install lacks skipped, every other column the
      layout showed kept after them in its own order, the six repeat columns dropped; applying it twice changes nothing
  L2  every agreed label is a real column (the two custom columns aside), and the six repeat columns are the ones
      stage_analysis hides by default
  L3  a fresh layout renders in the agreed order, without the repeat columns, and records the flag
  L4  a saved layout (with repeat columns, a column outside the list and a key no longer known) is laid out once:
      the agreed order, the outside column kept after it, the repeat and unknown keys gone
  L5  once applied, a column the owner moves stays where they put it (never laid out again)
  L6  Wrap Net shows the signed net and, on hover, the Bullish / Bearish split; no Wrap data is a dash
  L7  the Expert Take tooltip names the current momentum words and the S2 fading rule

Offline: a throwaway copy of the repo, synthetic prices, invented tickers.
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


APP = tempfile.mkdtemp(prefix="column_layout_")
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
           "tickers": {
               "ACME": {"stage": "S2 Advancing", "stage_weeks": 14, "stage_mom": "Accelerating", "wrap_bullish": 10,
                        "wrap_bearish": 2, "wrap_net": 8, "uploaded": "2026-12-19"},
               "ZED": {"stage": "S4 Decline", "stage_mom": "Declining", "wrap_bullish": 1, "wrap_bearish": 6,
                       "wrap_net": -5, "uploaded": "2026-12-19"},
           }}, open("stage_analysis.json", "w"))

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


def first_table(at):
    return next(b.value for b in at.markdown if "<table" in b.value)


def headers(html):
    return [re.sub(r"<[^>]+>", "", h).strip() for h in re.findall(r"<th[^>]*>(.*?)</th>", html, re.S)]



def row_cells(html, ticker):
    row = next(r for r in re.findall(r"<tr>(.*?)</tr>", html, re.S) if re.search(rf">{ticker}<", r))
    return re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)


def shown(cell):
    m = re.search(r"<summary[^>]*>(.*?)</summary>", cell, re.S)
    return re.sub(r"<[^>]+>", "", m.group(1) if m else cell).strip()


def bare(label):
    """A header's label without its info icon and tooltip."""
    return label.split(" \u24d8")[0].strip()


import column_layout as cl  # noqa: E402
import stage_analysis as sa  # noqa: E402
import glossary  # noqa: E402

# --- L1 reorder ---------------------------------------------------------------------------------------------
kbl = {lbl: f"k{n}" for n, lbl in enumerate(cl.RECOMMENDED_LABELS) if lbl != "% Off 52W High"}
kbl.update({"Company Name": "company_name", "Wrap Bullish": "wrap_bullish", "Wrap Extra Count": "wrap_extra_count"})
saved = ["company_name", kbl["Stage"], "wrap_bullish", kbl["Expert Take"], "wrap_extra_count"]
got = cl.reorder(saved, kbl)
want = [kbl[l] for l in cl.RECOMMENDED_LABELS if l in kbl] + ["company_name"]
check(got == want, "L1: the agreed columns first in order, the missing custom column skipped, the outside column "
      "kept after them, the repeat columns dropped")
check(cl.reorder(got, kbl) == got, "L1: applying it twice changes nothing")
check(len(cl.RECOMMENDED_LABELS) == len(set(cl.RECOMMENDED_LABELS)) == 76, "L1: 76 agreed columns (Thesis since 2026-12-20), none twice")

# --- L3 a fresh layout -------------------------------------------------------------------------------------
at = render()
if run(at, "fresh render"):
    picker = next(m for m in at.sidebar.multiselect if len(m.options) > 50)
    options = set(picker.options)
    missing = [l for l in cl.RECOMMENDED_LABELS if l not in options and l not in ("% Off 52W High", "% above 52W Low")]
    check(not missing, f"L2: every agreed label is a real column ({missing})")
    check(cl.REPEAT_HIDDEN_LABELS == sa.DEFAULT_HIDDEN_LABELS and cl.REPEAT_HIDDEN_LABELS <= options,
          "L2: the six repeat columns are real columns and the ones stage_analysis hides by default")
    cols = [bare(h) for h in headers(first_table(at))][2:]
    agreed = [l for l in cl.RECOMMENDED_LABELS if l in options]
    check(cols[:len(agreed)] == agreed, f"L3: a fresh layout renders the agreed order first ({cols[:8]} ...)")
    check(not set(cols) & cl.REPEAT_HIDDEN_LABELS, "L3: ...without the six repeat columns")
    check(json.load(open("column_prefs.json")).get(cl.LAYOUT_FLAG) is True, "L3: the layout is recorded as applied")

    # --- L6 Wrap Net -------------------------------------------------------------------------------------------
    html = first_table(at)
    raw_cols = [bare(h) for h in headers(html)]
    wn = raw_cols.index("Wrap Net")
    a, z, q = (row_cells(html, t)[wn] for t in ("ACME", "ZED", "QUX"))
    a_tip = a.replace("&#10;", "\n")
    check(shown(a) == "+8" and "Bullish signals: 10" in a_tip and "Bearish signals: 2" in a_tip,
          f"L6: Wrap Net shows +8 and its split on hover ({shown(a)})")
    check(shown(z) == "-5" and "Bearish signals: 6" in z.replace("&#10;", "\n"), f"L6: a negative net keeps its sign ({shown(z)})")
    check(shown(q) == "—", f"L6: no Wrap data is a dash ({shown(q)})")

# --- L4 a saved layout ---------------------------------------------------------------------------------------
json.dump({"order": ["company_name", "stage", "wrap_bullish", "wrap_extra_count", "no_such_column", "expert_take"],
           "stage_columns_added": True, "stage_vol_added": True, "stage_export_columns_added": True,
           "analyst_target_columns_added": True, "strength_scans_added": True, "conviction_added": True},
          open("column_prefs.json", "w"))
at = render()
if run(at, "saved layout"):
    prefs = json.load(open("column_prefs.json"))
    order = prefs["order"]
    check(order[-1] == "company_name" and order[0] == "expert_take" and order[order.index("expert_take") + 1] == "conviction",
          f"L4: laid out in the agreed order, the outside column (Company Name) kept last ({order[:4]} ... {order[-2:]})")
    check(not {"wrap_bullish", "wrap_extra_count", "no_such_column"} & set(order),
          "L4: the repeat columns and a key no longer known are gone")
    check(prefs.get(cl.LAYOUT_FLAG) is True, "L4: recorded as applied")

    # --- L5 moved afterwards: stays ----------------------------------------------------------------------------
    prefs["order"] = ["stage"] + [k for k in order if k != "stage"]
    json.dump(prefs, open("column_prefs.json", "w"))
    at = render()
    if run(at, "moved afterwards"):
        check(json.load(open("column_prefs.json"))["order"][0] == "stage", "L5: a column moved afterwards stays put")

# --- L7 the Expert Take tooltip ------------------------------------------------------------------------------
import stock_data as sd2  # noqa: E402
defs = glossary.column_definitions(dict(sd2.DEFAULT_SETTINGS), glossary.ema_col_labels(dict(sd2.DEFAULT_SETTINGS)))
et = defs["Expert Take"]
check("Accelerating or Recovering" in et and "Losing momentum or Declining" in et and "Strong/Recovering" not in et,
      "L7: the Expert Take tooltip names the current momentum words and the S2 fading rule")
check("Bullish" in defs["Wrap Net"] and "Hover" in defs["Wrap Net"], "L7: the Wrap Net glossary says the split is on hover")

shutil.rmtree(APP, ignore_errors=True)
print(f"FAILURES: {fails}")
sys.exit(1 if fails else 0)
