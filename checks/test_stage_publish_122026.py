"""The screener's publish sends the Stage fields exactly as stage_analysis.json has them (2026-12-20).

`market_lookup.keep_previous` fills a blank Stage field from the row already stored in the research library: right
for a live recompute or the library job, which have no upload. The screener's publish ran it too, so a field the
upload left blank kept the PREVIOUS upload's value. The TheWrap export of 2026-12-19 leaves many fields blank on
purpose, and after its first upload the library (what Claude chat reads) held an old S4 next to a Pending Expert Take
for 6 stocks the new export does not rate, an "S2 Weeks" for 97 stocks outside Stage 2 (the old weeks-in-any-stage
figure under the new label) and the old PEAD word "No" for 53.

  P1  keep_previous(keep_stage=False): a blank Stage field stays blank, a blank statement figure is still kept
  P2  the default still keeps the stored Stage (a live recompute has no upload)
  P3  keep_previous_values(stage_covered=...): a covered ticker publishes the upload's blanks, one the upload does
      not cover keeps the stored values (a missing or emptied file never blanks the library)
  P4  publish_screener end to end: a ticker in the file with no Stage publishes none (no stale S4, S2 Weeks or
      PEAD), a ticker the file lacks keeps the stored Stage, and Expert Take and Stage agree

Offline: in-memory stand-ins for the database and the data files; invented tickers.
"""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import market_lookup as ml  # noqa: E402
import publish_market as pm  # noqa: E402
import stock_data as sd  # noqa: E402

fails = 0


def check(ok, label):
    global fails
    print(("PASS " if ok else "FAIL ") + label)
    if not ok:
        fails += 1


STALE = {"stage": "S4 Decline", "stage_weeks": 18, "pead": "No", "stage_mom": "Weak ↓", "stage_uploaded": "2026-12-12",
         "roce": 7.0}

# --- P1 / P2 ------------------------------------------------------------------------------------------------
rec = {"ticker": "ACME", "company_name": "Acme", "metrics": {"last_close": 10.0, "stage_uploaded": "2026-12-19"}}
kept = ml.keep_previous(rec, {"ticker": "ACME", "metrics": dict(STALE)}, False, keep_stage=False)
m = rec["metrics"]
check(all(m.get(f) is None for f in ("stage", "stage_weeks", "pead", "stage_mom")),
      "P1: keep_stage=False leaves the upload's blank Stage fields blank")
check(m["stage_uploaded"] == "2026-12-19" and m["roce"] == 7.0 and kept == ["roce"],
      f"P1: ...the upload's own values stand and a blank statement figure is still kept ({kept})")
rec = {"ticker": "ACME", "company_name": "Acme", "metrics": {"last_close": 10.0}}
ml.keep_previous(rec, {"ticker": "ACME", "metrics": dict(STALE)}, False)
check(rec["metrics"]["stage"] == "S4 Decline" and rec["metrics"]["stage_weeks"] == 18,
      "P2: by default a blank Stage field is still taken from the stored row (a live recompute has no upload)")


# --- P3 -----------------------------------------------------------------------------------------------------
class FakeDB:
    saved = []

    def __init__(self, market):
        self.market = market

    def rows(self, tickers):
        return {t: self.market[t] for t in tickers if t in self.market}


stored = {"ACME": {"ticker": "ACME", "company_name": "Acme", "metrics": dict(STALE)},
          "ZED.NS": {"ticker": "ZED.NS", "company_name": "Zed", "metrics": dict(STALE, stage="S2 Advancing")}}
real_db = pm.market_lookup.MarketDB
pm.market_lookup.MarketDB = lambda conn: FakeDB(stored)
try:
    recs = [{"ticker": "ACME", "company_name": "Acme", "metrics": {"last_close": 10.0}},
            {"ticker": "ZED.NS", "company_name": "Zed", "metrics": {"last_close": 5.0}}]
    n = pm.keep_previous_values(object(), recs, {}, stage_covered={"ACME": {}}.keys())
finally:
    pm.market_lookup.MarketDB = real_db
check(recs[0]["metrics"].get("stage") is None and recs[0]["metrics"].get("pead") is None and recs[0]["metrics"]["roce"] == 7.0,
      "P3: a ticker the upload covers publishes its blanks; its statement figures are still kept")
check(recs[1]["metrics"]["stage"] == "S2 Advancing" and recs[1]["metrics"]["stage_weeks"] == 18 and n == 2,
      f"P3: a ticker the upload does not cover keeps the stored Stage ({n} kept something)")

# --- P4 -----------------------------------------------------------------------------------------------------
snapshot = {"generated_at": "2026-12-20T01:00:00+00:00", "per_market": {"wl1": [
    {"ticker": "ACME", "company_name": "Acme", "last_close": 10.0},           # in the file, no Stage (an ETF)
    {"ticker": "ZED.NS", "company_name": "Zed", "last_close": 5.0},           # in the file, S4, no S2 weeks, no drift
    {"ticker": "QUX", "company_name": "Qux", "last_close": 7.0}]}}            # not in the file at all
stage_file = {"meta": {}, "tickers": {
    "ACME": {"uploaded": "2026-12-19"},
    "ZED.NS": {"stage": "S4 Decline", "stage_mom": "Declining", "uploaded": "2026-12-19"}}}
db_rows = {"ACME": {"ticker": "ACME", "company_name": "Acme", "metrics": dict(STALE)},
           "ZED.NS": {"ticker": "ZED.NS", "company_name": "Zed", "metrics": dict(STALE)},
           "QUX": {"ticker": "QUX", "company_name": "Qux", "metrics": dict(STALE, stage="S2 Advancing")}}
published = []
saved = {name: getattr(target, name) for target, name in ((sd, "load_data_snapshot"), (sd, "load_settings"))}
saved_pm = {name: getattr(pm, name) for name in ("load_stage_analysis", "upsert", "write_catalog_and_settings")}
import expert_views  # noqa: E402
import fundamentals_eval  # noqa: E402
saved_ev, saved_fe = expert_views.load_expert_views, fundamentals_eval.load_fundamentals
sd.load_data_snapshot = lambda: snapshot
sd.load_settings = lambda: dict(sd.DEFAULT_SETTINGS)
pm.load_stage_analysis = lambda: stage_file
pm.upsert = lambda conn, records: published.extend(records) or len(records)
pm.write_catalog_and_settings = lambda conn, settings: 0
expert_views.load_expert_views = lambda: {}
fundamentals_eval.load_fundamentals = lambda: {}
pm.market_lookup.MarketDB = lambda conn: FakeDB(db_rows)
try:
    rc = pm.publish_screener(object())
finally:
    for name, fn in saved.items():
        setattr(sd, name, fn)
    for name, fn in saved_pm.items():
        setattr(pm, name, fn)
    expert_views.load_expert_views, fundamentals_eval.load_fundamentals = saved_ev, saved_fe
    pm.market_lookup.MarketDB = real_db
out = {r["ticker"]: r["metrics"] for r in published}
check(rc == 0 and set(out) == {"ACME", "ZED.NS", "QUX"}, f"P4: the publish ran ({rc}, {sorted(out)})")
a, z, q = out.get("ACME", {}), out.get("ZED.NS", {}), out.get("QUX", {})
check(all(a.get(f) is None for f in ("stage", "stage_weeks", "pead", "stage_mom")) and a.get("expert_take") == "Pending",
      f"P4: a stock the upload covers with no Stage publishes none, beside its Pending Expert Take ({a.get('stage')})")
check(z.get("stage") == "S4 Decline" and z.get("stage_mom") == "Declining" and z.get("stage_weeks") is None
      and z.get("pead") is None and z.get("expert_take") == "Caution",
      "P4: an S4 stock publishes no S2 Weeks and no drift: not the previous upload's 18 weeks and 'No'")
check(q.get("stage") == "S2 Advancing" and q.get("stage_weeks") == 18,
      "P4: a ticker the file does not cover keeps the stored Stage")

print("FAILURES:", fails)
sys.exit(fails)
