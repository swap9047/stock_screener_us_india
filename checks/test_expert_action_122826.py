"""Expert Take's label says what to do: "Accumulate · Add", "Accumulate · Wait for retracement", "Hold · Don't add"...
(owner, 2026-12-28; the same day Stage 2 became an Accumulate throughout, its label set by the 10W EMA alone). Since
2027-01-01 (owner: "add range from -1 to 4%") an Add runs from 1% under the 10W EMA to 4% over it; it was 0 to 5%.

The verdict word stays Accumulate / Hold / Caution / Pending (`expert_take`), so saved rules, alerts and the weekly
wrap-up read it as before; the full label is a field of its own (`expert_action`), filterable and published.

  Stage 2, from 1% below the 10W EMA to 4% above it        Accumulate · Add
  Stage 2, more than 4% above                              Accumulate · Wait for retracement
  Stage 2, more than 1% below                              Accumulate · Wait for strength
  Stage 1 on a Bullish Signal                              Accumulate · Add
  Stage 1 otherwise                                        Hold · Wait for breakout
  Stage 3                                                  Hold · Don't add
  Stage 1, 2 or 3 on TA Exit / Be Cautious; Stage 4        Caution
  no Stage                                                 Pending

  A1  the label of every row of the table, at its edges
  A2  on every Stage x TA x momentum x distance: the label opens with the verdict word, is one of the listed values,
      every listed value is reached, and Sentiment, Conviction, weekly RS and the 52-week high never move it
  A3  one function puts both fields on a row, and every path that sets the verdict sets the label with it: the app's
      rows, the publish, a live lookup
  A4  the label filters: offered best-first in the Filters panel, "Accumulate · Add" picks only those, a saved scan of
      it matches the same stocks, and a rule on the verdict word still matches every Accumulate alike
  A5  a rule on the label is kept out of the write-up's prompt, like one on the verdict (the model must not be shown
      its own last answer)
  A6  published in the trend group with its definition; the why text opens with the label
  A7  the rule's wording in the prompt, the glossary and the metric's description states the 10W lines, not the old strength test
  A8  rendered: the cell shows the label, sorting on Expert Take puts Add above the Waits, the ticker's hover names the
      label, the Expert Action column is offered but hidden, and the panel's filter leaves only the Add stock

Offline: invented tickers, synthetic prices, no network, no data files.
"""

import itertools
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

import alerts  # noqa: E402
import expert_views as ev  # noqa: E402
import filters  # noqa: E402
import glossary  # noqa: E402
import market_api as ma  # noqa: E402
import market_lookup as ml  # noqa: E402
import publish_market as pm  # noqa: E402
import quick_filters as qf  # noqa: E402
import stock_data as sd  # noqa: E402

fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


ADD, WAIT, STRENGTH = "Accumulate · Add", "Accumulate · Wait for retracement", "Accumulate · Wait for strength"
BREAKOUT, DONT = "Hold · Wait for breakout", "Hold · Don't add"
LABELS = [ADD, WAIT, STRENGTH, BREAKOUT, DONT, "Caution", "Pending"]
S1, S2, S3, S4 = "S1 Accumulation", "S2 Advancing", "S3 Distribution", "S4 Decline"


def row(stage=S2, ta="Maintain/Add", d=1.0, rs=20.0, off=5.0, mom=None, **kw):
    """A Stage 2 stock whose close is `d`% from a 10W EMA of 100 (None: no 10W EMA)."""
    return {"stage": stage, "ta_rules": ta, "stage_mom": mom, "rs_weekly": rs, "week52_distance": off,
            "last_close": 100.0 + (d or 0), "ema10": None if d is None else 100.0, **kw}


def take(r):
    return ev.expert_take_for_row(r, {})


# --- A1 ------------------------------------------------------------------------------------------------------
for r, want, why in (
    (row(d=0.0), ADD, "S2 on its 10W EMA"),
    (row(d=4.0), ADD, "...4.0% above it: the upper edge"),
    (row(d=4.1), WAIT, "...4.1% above: wait for a retracement"),
    (row(d=5.0), WAIT, "...5.0% above, an Add until 2027-01-01"),
    (row(d=45.0), WAIT, "...45% above: still Accumulate, wait"),
    (row(d=-0.1), ADD, "...0.1% below: still an Add"),
    (row(d=-1.0), ADD, "...1.0% below: the lower edge"),
    (row(d=-1.1), STRENGTH, "...1.1% below: wait for strength"),
    (row(d=-20.0), STRENGTH, "...20% below: the same"),
    (row(d=None), STRENGTH, "...no 10W EMA on the row: never an Add on a guess"),
    (row(rs=-30.0, off=60.0), ADD, "weekly RS and the 52-week high no longer count: a weak S2 stock within 4% is an Add"),
    (row(rs=None, off=None), ADD, "...nor does a row without them wait"),
    (row(rs=-30.0, off=60.0, d=20.0), WAIT, "...and a weak one 20% above waits for a retracement"),
    (row(ta="Momentum Fading"), ADD, "S2 on Momentum Fading: not a warning"),
    (row(ta="Wait/Watch", d=9.0), WAIT, "S2 on Wait/Watch, 9% above"),
    (row(ta=None), STRENGTH, "S2 with no TA reading: an Exit cannot be ruled out, so never an Add"),
    (row(ta=None, d=9.0), WAIT, "...9% above it waits for a retracement as any other"),
    (row(ta=None, d=-1.0), STRENGTH, "...and 1% below is no Add either"),
    (row(ta="Bullish Signal"), ADD, "S2 breakout within 4%"),
    (row(ta="Bullish Signal", d=12.0), WAIT, "S2 breakout 12% above: the same line"),
    (row(ta="Bullish Signal", d=-9.0), STRENGTH, "S2 breakout that fell 9% below the 10W"),
    (row(ta="Exit"), "Caution", "S2 on Exit"),
    (row(ta="Be Cautious"), "Caution", "S2 on Be Cautious"),
    (row(stage=S1, ta="Bullish Signal", d=12.0), ADD, "S1 breakout"),
    (row(stage=S1), BREAKOUT, "S1 basing, however strong"),
    (row(stage=S1, mom="Recovering", ta="Exit"), BREAKOUT, "S1 turning over a TA Exit"),
    (row(stage=S1, ta="Exit"), "Caution", "S1 on Exit, not turning"),
    (row(stage=S3), DONT, "S3"),
    (row(stage=S3, ta="Bullish Signal"), DONT, "S3 on a Bullish Signal"),
    (row(stage=S3, ta="Be Cautious"), "Caution", "S3 on Be Cautious"),
    (row(stage=S4, ta="Bullish Signal"), "Caution", "S4 whatever TA says"),
    (row(stage=None), "Pending", "no Stage"),
):
    got = take(r).get("label")
    check(got == want, f"A1: {why} -> {want} (got {got})")
for d, want in ((2.3, "S2, 2.3% above the 10W EMA (within 4%)"), (12.0, "S2, 12.0% above the 10W EMA: wait for it to come back within 4%"),
                (-0.8, "S2, 0.8% below the 10W EMA (within 1%)"),
                (-3.4, "S2, 3.4% below the 10W EMA: wait for it to get back within 1%")):
    check(take(row(d=d))["reasons"][0] == want, f"A1: the reason gives the distance and what it waits for ({take(row(d=d))['reasons'][0]})")
check("Weekly RS -4.0 · 22.5% under the 52W high" in take(row(rs=-4.0, off=22.5))["reasons"][-1],
      "A1: weekly RS and the distance to the high stay in the reasons, as context")

# --- A2 ------------------------------------------------------------------------------------------------------
seen, bad = set(), []
for stage, ta, mom, d, rs, off in itertools.product(
        (S1, S2, S3, S4, None, "Unknown"),
        ("Bullish Signal", "Maintain/Add", "Wait/Watch", "Momentum Fading", "Be Cautious", "Exit", None),
        ("Accelerating", "Declining", None), (-20.0, -1.6, -1.5, 0.0, 5.0, 5.1, 30.0, None), (25.0, 3.0, None), (2.0, 30.0, None)):
    r = row(stage, ta, d, rs, off, mom)
    t = take(r)
    label = t.get("label")
    seen.add(label)
    if label not in LABELS or label.split(" · ")[0].upper() != t["verdict"]:
        bad.append((stage, ta, d, label, t["verdict"]))
    for other in ({"sentiment": "Positive", "conviction": "High"}, {"sentiment": "Negative", "conviction": "Low"},
                  {"rs_weekly": 40.0, "week52_distance": 0.0}):
        if take(dict(r, **other)).get("label") != label:
            bad.append(("moved by", other, stage, ta))
check(not bad, f"A2: the label opens with the verdict word, is a listed value, and nothing else moves it ({bad[:2] or 'all agree'})")
check(seen == set(LABELS), f"A2: every listed label is reached ({sorted(map(str, seen ^ set(LABELS))) or 'all'})")
check(list(getattr(ev, "EXPERT_ACTIONS", ())) == LABELS == filters.CATEGORICAL_METRICS.get("expert_action"),
      "A2: expert_views and filters hold the same labels, best first")

# --- A3 ------------------------------------------------------------------------------------------------------
if hasattr(ev, "attach_expert_take"):
    r = row(d=9.0)
    check(ev.attach_expert_take(r, {}) is r and (r["expert_take"], r["expert_action"]) == ("Accumulate", WAIT),
          "A3: attach_expert_take sets the verdict word and the label")
else:
    check(False, "A3: expert_views.attach_expert_take exists")
rows = [{"ticker": "ACME", **{k: v for k, v in row(d=9.0).items() if k != "stage"}}, {"ticker": "ZED.NS", **row(stage=None)}]
stage_file = {"meta": {}, "tickers": {"ACME": {"stage": S2, "uploaded": "2026-12-26"}}}
sd.apply_view_fields_to_rows(rows, fundamentals={}, expert_views={}, interested=set(), stage=stage_file)
check([(r["expert_take"], r.get("expert_action")) for r in rows] == [("Accumulate", WAIT), ("Pending", "Pending")],
      f"A3: the app's and the alert job's rows carry both ({[(r['expert_take'], r.get('expert_action')) for r in rows]})")
snap = {"generated_at": "2026-12-28T01:00:00+00:00", "per_market": {"wl1": [
    {"ticker": "ACME", "company_name": "Acme", **row(stage=S4, d=2.0), "expert_take": "Caution", "expert_action": "Caution"}]}}
recs = pm.screener_records(snap, {}, {}, dict(sd.DEFAULT_SETTINGS), stage=stage_file)
m = (recs[0] if isinstance(recs, list) else next(iter(recs.values())))["metrics"]
check((m.get("expert_take"), m.get("expert_action")) == ("Accumulate", ADD),
      f"A3: the publish decides both with the upload, not the snapshot's ({m.get('expert_take')}, {m.get('expert_action')})")
src = Path(ml.__file__).read_text()
check("attach_expert_take(" in src and "attach_expert_take(" in Path(ma.__file__).read_text()
      and "attach_expert_take(" in Path(pm.__file__).read_text() and "attach_expert_take(" in Path(sd.__file__).read_text(),
      "A3: the live lookup, the library job, the publish and the app all go through that function")
check(not [f for f in ("market_lookup.py", "market_api.py", "publish_market.py", "stock_data.py")
           if re.search(r'\["expert_take"\]\s*=', (REPO / f).read_text())],
      "A3: ...and none of them sets the verdict on its own, which would leave the label behind")

# --- A4 ------------------------------------------------------------------------------------------------------
metrics = sd.get_filterable_metrics(dict(sd.DEFAULT_SETTINGS))
check(metrics.get("Expert Action") == "expert_action", "A4: Expert Action is filterable and usable in alert rules")
choice = next((c for c in qf.column_choices(metrics) if c[2] == "expert_action"), None)
check(choice == ("Expert Action", "cat", "expert_action") and qf.options_for("cat", "expert_action") == LABELS,
      f"A4: the Filters panel offers it as a pick-list, best first ({choice})")
book = {"a": row(d=1.0), "b": row(d=9.0), "c": row(d=-2.0), "d": row(stage=S4)}
if hasattr(ev, "attach_expert_take"):
    for r in book.values():
        ev.attach_expert_take(r, {})
spec, _ = qf.make_cat("Expert Action", "expert_action", [ADD])
check([k for k, r in book.items() if qf.passes_all(r, [spec])] == ["a"]
      and [k for k, r in book.items() if filters.passes_filter_chain(r, qf.to_conditions([spec]))] == ["a"],
      "A4: 'Accumulate · Add' picks only the Add stock, and so does the scan saved from it")
word = {"metric_a": "expert_take", "operator": "==", "compare_type": "value", "value": "Accumulate"}
check([k for k, r in book.items() if filters.passes_filter(r, word)] == ["a", "b", "c"],
      "A4: a saved rule on the verdict word matches every Accumulate alike")

# --- A5 ------------------------------------------------------------------------------------------------------
rule = {"id": "r1", "conditions": [dict(word, metric_a="expert_action", value=ADD)]}
check(alerts.rules_using_prior_verdict([rule]) == {"r1"}, "A5: a rule on the label counts as one on the verdict")

# --- A6 ------------------------------------------------------------------------------------------------------
check("expert_action" in ma.PUBLIC_FIELDS and "expert_action" in [f for f, *_ in ma.METRIC_GROUPS["trend"][1]],
      "A6: published in the trend group")
cat = {c["field"]: c for c in ma.catalog(dict(sd.DEFAULT_SETTINGS))}
check("expert_action" in cat and "Add" in cat["expert_action"]["description"], "A6: ...with a definition")
why = ma.public_record({"ticker": "ACME", **row(d=9.0)}, "library")["metrics"]["expert_take_why"]
check(why.startswith("Accumulate · Wait for retracement: S2, 9.0% above the 10W EMA"), f"A6: the why text opens with the label ({why[:60]})")

# --- A7 ------------------------------------------------------------------------------------------------------
settings = dict(sd.DEFAULT_SETTINGS)
defs = glossary.column_definitions(settings, glossary.ema_col_labels(settings))
prompt = ev.build_expert_prompt({"ticker": "ACME", "company_name": "Acme", "market": "wl1", **row(d=9.0)}, "", "", {})
texts = {"the prompt": prompt, "the glossary": defs["Expert Take"], "the metric": cat["expert_take"]["description"]}
for name, text in texts.items():
    check("1% below" in text and "4% above" in text and "1.5%" not in text and "retracement" in text and "strength" in text and "strong stock" not in text
          and "RS above 10" not in text and "15%" not in text, f"A7: {name} states the 10W lines and not the old strength test")
check("Expert Action" in defs and all(x in defs["Expert Action"] for x in LABELS[:5]),
      "A7: the glossary explains each label")
check(WAIT in prompt, "A7: the write-up is told the label it is written for")
check((ev.EXPERT_10W_ADD_LOW, ev.EXPERT_10W_ADD_PCT) == (-1.0, 4.0) and not hasattr(ev, "EXPERT_RS_MIN") and not hasattr(ev, "EXPERT_HIGH_PCT"),
      "A7: two limits, 1% below and 4% above the 10W; the strength limits are gone")
check(all("from 1% below" in t and "4% above" in t and "1.5%" not in t and "5% above" not in t
          for t in (cat["expert_action"]["description"], defs["Expert Action"])),
      "A7: the label's own definitions give both limits, and not the old ones")

# --- A8 rendered ----------------------------------------------------------------------------------------------
APP = tempfile.mkdtemp(prefix="expert_action_")
shutil.rmtree(APP)
shutil.copytree(REPO, APP, ignore=shutil.ignore_patterns(
    ".git", "*.json", ".env", "__pycache__", "data", "checks", "docs", ".claude", ".agents", ".github", ".devcontainer"))
os.chdir(APP)
for name in [n for n, mod in list(sys.modules.items()) if str(getattr(mod, "__file__", "") or "").startswith(str(REPO) + os.sep)]:
    if name != "__main__":
        del sys.modules[name]
sys.path[:] = [p for p in sys.path if p != str(REPO)]
sys.path.insert(0, APP)
for k in ("DATA_REPO_TOKEN", "GITHUB_TOKEN", "DISCORD_WEBHOOK_URL", "GEMINI_API_KEY", "AUTH_USERNAME", "AUTH_PASSWORD"):
    os.environ[k] = ""
os.environ["SKIP_GITHUB_PULL"] = "1"

# Listed so that neither the file order nor the alphabet gives the order the sort must produce.
WANT = {"EWAIT": WAIT, "BCAUT": "Caution", "GADD": ADD, "ADONT": DONT, "FBASE": BREAKOUT, "CPEND": "Pending", "DWEAK": STRENGTH}
CRAFT = {"EWAIT": row(d=12.0), "BCAUT": row(stage=S4), "GADD": row(d=1.0), "ADONT": row(stage=S3), "FBASE": row(stage=S1),
         "CPEND": row(stage=None), "DWEAK": row(d=-3.0)}
TICKERS = list(WANT)
json.dump({"wl1": {"label": "List 1", "benchmark": "SPY"}}, open("markets.json", "w"))
json.dump({"wl1": TICKERS}, open("watchlist.json", "w"))
json.dump({"all_invested": ["wl1"], "all_watchlist": ["wl1"]}, open("watchlist_groups.json", "w"))
json.dump({t: {"index": "S&P 500", "benchmark": "SPY"} for t in TICKERS}, open("ticker_index.json", "w"))
json.dump({"meta": {"uploaded_at": "2026-12-26T12:00:00Z"}, "tickers": {
    t: {"stage": r["stage"], "uploaded": "2026-12-26"} for t, r in CRAFT.items() if r["stage"]}}, open("stage_analysis.json", "w"))
json.dump({"sort_by_wl1_1": "Expert Take", "sort_dir_wl1_1": "↑"}, open("column_prefs.json", "w"))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import yfinance as yf  # noqa: E402

DATES = pd.bdate_range(end="2026-12-24", periods=400)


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
for r in _per_market["wl1"]:
    r.update({k: v for k, v in CRAFT[r["ticker"]].items() if k not in ("stage", "stage_mom")})
sd2.save_data_snapshot(_as_of, _per_market, settings=_settings)

import breadth_charts  # noqa: E402
from streamlit.testing.v1 import AppTest  # noqa: E402

breadth_charts.is_mobile = lambda ua: False


def render(**state):
    at = AppTest.from_file(os.path.join(APP, "app.py"), default_timeout=600)
    at.session_state["authenticated"] = True
    for k, v in state.items():
        at.session_state[k] = v
    at.run()
    check(not at.exception, f"A8: the app renders ({[str(e.value)[:200] for e in at.exception]})")
    return at


def table(at):
    """([header], {ticker: [cell html]}) of the first table, tickers in the order shown."""
    html = next((b.value for b in at.markdown if "<table" in b.value), "")
    heads = [re.sub(r"<[^>]+>", "", h).strip() for h in re.findall(r"<th[^>]*>(.*?)</th>", html, re.S)]
    out = {}
    for tr in re.findall(r"<tr>(.*?)</tr>", html, re.S):
        cells = re.findall(r"<td[^>]*>.*?</td>", tr, re.S)
        t = next((t for t in TICKERS if cells and re.search(rf">{t}<", cells[0])), None)
        if t:
            out[t] = cells
    return heads, out


at = render()
heads, cells = table(at)
i_et = next((i for i, h in enumerate(heads) if h.startswith("Expert Take")), None)
check(i_et is not None and set(cells) == set(TICKERS), f"A8: the table shows every stock ({heads[:4]}, {len(cells)})")
plain = {t: re.sub(r"<[^>]+>", "", c[i_et]).replace("&#x27;", "'").strip() for t, c in cells.items()} if i_et is not None else {}
dots = {"Accumulate": "🟢", "Hold": "🟡", "Caution": "🔴", "Pending": "⚪"}
wrong = {t: plain.get(t) for t, want in WANT.items() if not str(plain.get(t)).startswith(f"{dots[want.split(' ')[0]]} {want}")}
check(not wrong, f"A8: each cell shows its colour and its label ({wrong or 'all'})")


def cell_colours(at, col):
    """{ticker: colour} of one column: the Styler keeps the colours in its style block, keyed by cell id."""
    html = next((b.value for b in at.markdown if "<table" in b.value), "")
    by_id = {}
    for ids, body in re.findall(r"((?:#T_\w+,?\s*)+)\{([^}]*)\}", html):
        c = re.search(r"(?<![-\w])color:\s*(#[0-9a-fA-F]{6})", body)
        if c:
            by_id.update({x: c[1].lower() for x in re.findall(r"#(T_\w+)", ids)})
    return {t: by_id.get((re.search(r'id="(T_\w+)"', c[col]) or [None, None])[1]) for t, c in table(at)[1].items()}


colours = cell_colours(at, i_et) if i_et is not None else {}
check(colours.get("GADD") == colours.get("EWAIT") == colours.get("DWEAK") == "#1e8449"
      and colours.get("FBASE") == colours.get("ADONT") == "#d4ac0d"
      and colours.get("BCAUT") == "#c0392b", f"A8: green, yellow and red follow the verdict word ({colours})")
order = [WANT[t] for t in cells]
check(order == LABELS, f"A8: sorted on Expert Take, Add comes first and the Holds after every Accumulate ({order})")
check('title="Expert Take: Accumulate · Wait for retracement' in cells.get("EWAIT", [""])[0], "A8: the ticker's hover names the label")
check(not any(h.startswith("Expert Action") for h in heads), "A8: the Expert Action column repeats the cell, so it starts hidden")
picker = next((m for m in at.sidebar.multiselect if m.label == "Columns to show"), None)
check(picker is not None and "Expert Action" in picker.options, "A8: ...and is offered in the column picker")
shown = json.load(open("column_prefs.json"))
json.dump({**shown, "order": ["expert_take", "expert_action"]}, open("column_prefs.json", "w"))
at = render()
heads, cells = table(at)
i_ea = next((i for i, h in enumerate(heads) if h.startswith("Expert Action")), None)
got = {t: re.sub(r"<[^>]+>", "", c[i_ea]).replace("&#x27;", "'").strip() for t, c in cells.items()} if i_ea is not None else {}
check(got == WANT and cell_colours(at, i_ea).get("GADD") == "#1e8449", f"A8: shown on purpose, the column reads the label, coloured ({got})")
at = render(qf_specs_wl1=[{"kind": "cat", "metric": "expert_action", "label": "Expert Action", "values": [ADD], "id": "x1", "join": "AND"}])
check(list(table(at)[1]) == ["GADD"], f"A8: the panel's filter leaves only the Add stock ({list(table(at)[1])})")

print("FAILURES:", fails)
sys.exit(1 if fails else 0)
