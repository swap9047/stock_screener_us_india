"""The app with no data snapshot at all (2026-11-29).

A container whose bootstrap had no data_snapshot.json to download showed "No data snapshot found. Click Refresh
Data ..." and then stopped with NameError: `as_of` was set on every path but that one, and the sidebar caption read
it. Every tab, the sidebar below the caption and the end-of-run config push were lost.

  N1  the page renders with no exception, the warning is shown and the caption says there is no data yet
  N2  every tab renders (each AppTest run is given the tab, as AGENTS.md says)

Offline: a throwaway copy of the repo with invented watchlists and no snapshot; nothing is fetched (a plain load
never calls Yahoo).
"""

import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


APP = tempfile.mkdtemp(prefix="no_snapshot_")
shutil.rmtree(APP)
shutil.copytree(REPO, APP, ignore=shutil.ignore_patterns(
    ".git", "*.json", ".env", "__pycache__", "data", "checks", "docs", ".claude", ".agents", ".github", ".devcontainer"))
os.chdir(APP)
sys.path.insert(0, APP)
for k in ("DATA_REPO_TOKEN", "GITHUB_TOKEN", "DISCORD_WEBHOOK_URL", "GEMINI_API_KEY", "AUTH_USERNAME", "AUTH_PASSWORD"):
    os.environ[k] = ""
os.environ["SKIP_GITHUB_PULL"] = "1"

json.dump({"wl1": {"label": "List 1", "benchmark": "SPY"}, "wl2": {"label": "List 2", "benchmark": "^CRSLDX"}},
          open("markets.json", "w"))
json.dump({"wl1": ["ACME"], "wl2": ["ZED.NS"]}, open("watchlist.json", "w"))
json.dump({"all_invested": ["wl1"], "all_watchlist": ["wl2"]}, open("watchlist_groups.json", "w"))
assert not os.path.exists("data_snapshot.json")

import yfinance as yf  # noqa: E402


def _no_network(*a, **kw):
    raise AssertionError("a plain load must not call Yahoo")


yf.download = _no_network

from streamlit.testing.v1 import AppTest  # noqa: E402


def render(tab=None):
    at = AppTest.from_file(os.path.join(APP, "app.py"), default_timeout=300)
    at.session_state["authenticated"] = True
    if tab:
        at.session_state["main_tabs"] = tab
    at.run()
    return at


at = render()
errors = [str(e.value)[:300] for e in at.exception]
check(not errors, f"N1: the page renders with no snapshot ({errors})")
check(any("No data snapshot found" in w.value for w in at.warning), "N1: the 'no data snapshot' warning is shown")
check(any("no data yet" in c.value for c in at.sidebar.caption), "N1: the sidebar caption says there is no data yet")
check(not any("None" in c.value and "Data as of" in c.value for c in at.sidebar.caption),
      "N1: the caption never prints 'None'")

tabs = [t.label for t in at.tabs]
for label in tabs:
    at_t = render(label)
    errs = [str(e.value)[:200] for e in at_t.exception]
    check(not errs, f"N2: tab '{label}' renders with no snapshot ({errs})")
check(len(tabs) >= 4, f"N2: the tab strip was found ({tabs})")

os.chdir(REPO)
shutil.rmtree(APP, ignore_errors=True)
print("FAILURES:", fails)
sys.exit(fails)
