"""Quick Conviction and Stage filters in each tab's Filters panel (owner, 2026-12-04).

Two multi-selects next to Trend / Vol Trend / Expert Take: Conviction (High / Medium / Low) and the current Stage
(S1 / S2 / S3 / S4). Empty means no filter; a pick keeps the stocks whose own column says so; a stock with no Stage
shows only while the Stage box is empty; the Filters label counts them as active.

  Q1  stage_code: "S2 Advancing" -> S2, anything else -> None
  Q2  the rendered tab: each filter alone, both together, and the active count in the panel's label

Offline: invented tickers, no data files, no network.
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

import stage_analysis as sa  # noqa: E402

fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


# --- Q1 ------------------------------------------------------------------------------------------------------
for value, want in [("S1 Accumulation", "S1"), ("S2 Advancing", "S2"), ("S3 Distribution", "S3"), ("S4 Decline", "S4"),
                    ("s2 advancing", "S2"), ("Unknown", None), ("", None), (None, None), ("S5 Other", None),
                    ("S2", "S2"), (3, None)]:
    check(sa.stage_code(value) == want, f"Q1: stage_code({value!r}) is {want!r}")
check(sa.STAGE_CODES == ["S1", "S2", "S3", "S4"], "Q1: the choices are S1..S4, in order")

# --- Q2 the rendered tab ---------------------------------------------------------------------------------------
GROUPS = {"strength": ["Scan A", "Scan B", "Scan C", "Scan D", "Scan E", "Scan F"]}
TICKERS = ["ACME.NS", "ZED.NS", "MID.NS", "NOS.NS"]
stage = {"meta": {}, "tickers": {
    # ACME: Positive-by-export, 6 strength scans -> High, S2.  ZED: poor, no scans -> Low, S4.
    # MID: neutral words, 3 strength scans -> Medium, S2.  NOS: not in the export at all (no Stage).
    "ACME.NS": {"stage": "S2 Advancing", "curr_result": "Excellent", "curr_mgmt": "Optimistic",
                "scans": GROUPS["strength"], "scan_count": 6, "uploaded": "2026-12-04"},
    "ZED.NS": {"stage": "S4 Decline", "curr_result": "Poor", "curr_mgmt": "Bearish", "scans": [], "scan_count": 0,
               "uploaded": "2026-12-04"},
    "MID.NS": {"stage": "S2 Advancing", "curr_result": "Average", "curr_mgmt": "Neutral",
               "scans": ["Scan A", "Scan B", "Scan C"], "scan_count": 3, "uploaded": "2026-12-04"}}}
# NOS has no Stage and no scans, so Conviction falls back to the price rule and grades it Medium too.
EXPECT_CONV = {"ACME.NS": "High", "ZED.NS": "Low", "MID.NS": "Medium", "NOS.NS": "Medium"}

APP = tempfile.mkdtemp(prefix="quickfilters_")
shutil.rmtree(APP)
shutil.copytree(REPO, APP, ignore=shutil.ignore_patterns(
    ".git", "*.json", ".env", "__pycache__", "data", "checks", "docs", ".claude", ".agents", ".github", ".devcontainer"))
os.chdir(APP)
sys.path[:] = [p for p in sys.path if p != str(REPO)]
sys.path.insert(0, APP)
for _name in [n for n, m in sys.modules.items() if str(getattr(m, "__file__", "") or "").startswith(str(REPO))]:
    del sys.modules[_name]
for k in ("DATA_REPO_TOKEN", "GITHUB_TOKEN", "DISCORD_WEBHOOK_URL", "GEMINI_API_KEY", "AUTH_USERNAME", "AUTH_PASSWORD"):
    os.environ[k] = ""
os.environ["SKIP_GITHUB_PULL"] = "1"

json.dump({"wl1": {"label": "List 1", "benchmark": "^CRSLDX"}}, open("markets.json", "w"))
json.dump({"wl1": TICKERS}, open("watchlist.json", "w"))
json.dump({"all_invested": ["wl1"], "all_watchlist": ["wl1"]}, open("watchlist_groups.json", "w"))
json.dump({t: {"index": "Nifty 500", "benchmark": "^CRSLDX"} for t in TICKERS}, open("ticker_index.json", "w"))
json.dump(stage, open("stage_analysis.json", "w"))
json.dump({"scan_groups": GROUPS}, open("settings.json", "w"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import yfinance as yf  # noqa: E402

DATES = pd.bdate_range(end="2026-12-03", periods=400)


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


def render(conv=None, stg=None):
    at = AppTest.from_file(os.path.join(APP, "app.py"), default_timeout=600)
    at.session_state["authenticated"] = True
    at.session_state["main_tabs"] = "List 1"
    if conv is not None:
        at.session_state["f_conv_wl1"] = conv
    if stg is not None:
        at.session_state["f_stage_wl1"] = stg
    at.run()
    return at


def shown(at):
    html = next((b.value for b in at.markdown if "<table" in b.value), "")
    return {t for t in TICKERS if re.search(rf">{re.escape(t)}<", html)}


def filters_label(at):
    return next((e.label for e in at.expander if e.label.startswith("Filters")), None)


at = render()
check(not at.exception, f"Q2: the app renders ({[str(e.value)[:200] for e in at.exception]})")
check(shown(at) == set(TICKERS) and filters_label(at) == "Filters",
      f"Q2: nothing picked shows every stock and no active count ({sorted(shown(at))}, {filters_label(at)})")
conv_box = next((m for m in at.multiselect if m.key == "f_conv_wl1"), None)
stage_box = next((m for m in at.multiselect if m.key == "f_stage_wl1"), None)
check(conv_box is not None and conv_box.options == ["High", "Medium", "Low"], "Q2: the Conviction box offers High / Medium / Low")
check(stage_box is not None and stage_box.options == ["S1", "S2", "S3", "S4"], "Q2: the Stage box offers S1..S4")

# Conviction is read from the rendered rows' own grade, so the expectation below is the stocks' real labels.
for t, want in EXPECT_CONV.items():
    row = next((r for r in re.findall(r"<tr>(.*?)</tr>", next(b.value for b in at.markdown if "<table" in b.value), re.S)
                if re.search(rf">{re.escape(t)}<", r)), "")
    check(f">{want}<" in row.replace("</summary>", "<") or f"{want}</summary>" in row, f"Q2: {t} reads {want}")

at = render(conv=["High"])
check(shown(at) == {"ACME.NS"} and filters_label(at) == "Filters (1 active)",
      f"Q2: Conviction High keeps ACME only, 1 active ({sorted(shown(at))}, {filters_label(at)})")
at = render(conv=["High", "Low"])
check(shown(at) == {"ACME.NS", "ZED.NS"}, f"Q2: High + Low keeps both ({sorted(shown(at))})")
at = render(conv=["Medium"])
check(shown(at) == {"MID.NS", "NOS.NS"}, f"Q2: Medium keeps the two Medium stocks, the one with no Stage included ({sorted(shown(at))})")
at = render(stg=["S2"])
check(shown(at) == {"ACME.NS", "MID.NS"} and filters_label(at) == "Filters (1 active)",
      f"Q2: Stage S2 keeps the two S2 stocks, and the stock with no Stage drops out ({sorted(shown(at))}, {filters_label(at)})")
at = render(stg=["S4"])
check(shown(at) == {"ZED.NS"}, f"Q2: Stage S4 keeps ZED ({sorted(shown(at))})")
at = render(stg=["S1", "S3"])
check(shown(at) == set(), f"Q2: a Stage nobody is in shows nothing ({sorted(shown(at))})")
at = render(stg=["S2", "S4"])
check(shown(at) == {"ACME.NS", "MID.NS", "ZED.NS"}, f"Q2: S2 + S4 ({sorted(shown(at))})")
at = render(conv=["High", "Medium"], stg=["S2"])
check(shown(at) == {"ACME.NS", "MID.NS"} and filters_label(at) == "Filters (2 active)",
      f"Q2: both filters combine by AND, 2 active ({sorted(shown(at))}, {filters_label(at)})")
at = render(conv=["Low"], stg=["S2"])
check(shown(at) == set(), f"Q2: Low and S2 together match nobody ({sorted(shown(at))})")
cap = next((m.value for m in at.markdown if "Showing" in m.value), "")
check("Showing 0 of 3 tickers" in cap or "Showing 0 of 4 tickers" in cap, f"Q2: the count line follows ({cap})")

os.chdir(REPO)
print("FAILURES:", fails)
sys.exit(fails)
