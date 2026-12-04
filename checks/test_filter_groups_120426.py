"""OR groups and a Stage item in the shared condition chain (owner, 2026-12-04).

The Filters panel can OR some criteria together and save its filters as a scan, so the chain engine that panel,
Advanced filters, scans and the nightly alert job all share learns two composite items next to the existing
{"type": "rule"}: {"type": "any", "conditions": [...]} (true if ANY inner item is) and {"type": "stage",
"values": ["S2"]} (the current Stage as S1..S4, which a plain metric condition cannot say: the stored value is the
whole label). A rule without them behaves exactly as before.

  E1  passes_filter_chain: a mixed chain's truth table, malformed items failing closed
  E2  describers: parentheses for a group, "Stage is S2"
  E3  flatten_conditions / leaf_metrics and the alert code that walks conditions
  Q   quick_filters: ids, joins, groups, conversion to chain items (added with the panel work)

Offline: invented tickers, no data files, no network.
"""

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


import alerts  # noqa: E402
import filters  # noqa: E402


def cond(metric, op, value):
    return {"metric_a": metric, "operator": op, "compare_type": "value", "value": value}


ROWS = {
    "ACME": {"ticker": "ACME", "rsi14_daily": 70, "rs_weekly": 5, "trailing_pe": 20, "stage": "S2 - S2 (Developing 8P)"},
    "ZED.NS": {"ticker": "ZED.NS", "rsi14_daily": 40, "rs_weekly": 12, "trailing_pe": 20, "stage": "S3 Topping"},
    "QUX": {"ticker": "QUX", "rsi14_daily": 40, "rs_weekly": 5, "trailing_pe": 20, "stage": "S2 Advancing"},
    "NOS": {"ticker": "NOS", "rsi14_daily": 70, "rs_weekly": 5, "trailing_pe": 20, "stage": "Unknown"},
    "BLK": {"ticker": "BLK", "rsi14_daily": 70, "rs_weekly": 12, "trailing_pe": 20},
}
ANY = {"type": "any", "conditions": [cond("rsi14_daily", ">", 60), cond("rs_weekly", ">", 10)]}
STAGE2 = {"type": "stage", "values": ["S2"]}

# --- E1 ---------------------------------------------------------------------------------------------------
chain = [cond("trailing_pe", "<", 30), dict(ANY, logic="AND"), dict(STAGE2, logic="AND")]
got = {t for t, r in ROWS.items() if filters.passes_filter_chain(r, chain)}
check(got == {"ACME"}, f"E1: P/E AND (RSI OR RS) AND Stage S2 -> only ACME ({sorted(got)})")
only_any = {t for t, r in ROWS.items() if filters.passes_filter_chain(r, [ANY])}
check(only_any == {"ACME", "ZED.NS", "NOS", "BLK"}, f"E1: an OR group alone matches either side ({sorted(only_any)})")
only_stage = {t for t, r in ROWS.items() if filters.passes_filter_chain(r, [STAGE2])}
check(only_stage == {"ACME", "QUX"}, f"E1: Stage S2 matches the label's S2 only, never blank / Unknown ({sorted(only_stage)})")
multi = {t for t, r in ROWS.items() if filters.passes_filter_chain(r, [dict(STAGE2, values=["S2", "S3"])])}
check(multi == {"ACME", "ZED.NS", "QUX"}, "E1: a Stage item takes several codes")
# Two separate OR groups: the case a left-to-right chain cannot write.
two = [ANY, {"type": "any", "conditions": [cond("trailing_pe", ">", 100), dict(STAGE2)], "logic": "AND"}]
got2 = {t for t, r in ROWS.items() if filters.passes_filter_chain(r, two)}
check(got2 == {"ACME"}, f"E1: (A OR B) AND (C OR D) ({sorted(got2)})")
for label, bad in (("empty", {"type": "any", "conditions": []}), ("none", {"type": "any", "conditions": None}),
                   ("missing", {"type": "any"}), ("not a list", {"type": "any", "conditions": "x"}),
                   ("non-dict member", {"type": "any", "conditions": ["x", 3, None]}),
                   ("stage without values", {"type": "stage"}), ("stage values not a list", {"type": "stage", "values": "S2"})):
    try:
        res = filters.passes_filter_chain(ROWS["ACME"], [bad])
    except Exception as e:  # noqa: BLE001
        res = f"raised {e!r}"
    check(res is False, f"E1: a malformed {label} item fails closed, never raises ({res!r})")
# A rule reference inside a group resolves against rule_truth like a top-level one.
ref_any = {"type": "any", "conditions": [{"type": "rule", "rule_id": "r1"}, cond("rs_weekly", ">", 10)]}
truth = {"r1": {"ACME": True}}
check(filters.passes_filter_chain(ROWS["ACME"], [ref_any], truth) and not filters.passes_filter_chain(ROWS["QUX"], [ref_any], truth),
      "E1: a rule reference inside a group resolves against the rule truth map")
check(filters.passes_filter_chain(ROWS["ACME"], [cond("rsi14_daily", ">", 60)]) is True
      and filters.passes_filter_chain(ROWS["QUX"], [cond("rsi14_daily", ">", 60), cond("rs_weekly", ">", 1)]) is False,
      "E1: a chain with no composite item is unchanged")

# --- E2 ---------------------------------------------------------------------------------------------------
LABELS = {"rsi14_daily": "RSI-D", "rs_weekly": "RS-W", "trailing_pe": "P/E"}
text = filters.describe_chain(chain, LABELS)
check(text == "P/E < 30 AND (RSI-D > 60 OR RS-W > 10) AND Stage is S2", f"E2: describe_chain ({text!r})")
check(filters.describe_filter(dict(STAGE2, values=["S2", "S3"]), LABELS) == "Stage is S2 / S3", "E2: several codes")
check(filters.describe_filter({"type": "any", "conditions": []}, LABELS) == "()", "E2: an empty group still describes")
vals = filters.describe_chain_with_values(ROWS["ACME"], chain, LABELS)
check("(RSI-D[70] > 60[60] OR RS-W[5] > 10[10])" in vals and "Stage is S2" in vals, f"E2: values form ({vals!r})")

# --- E3 ---------------------------------------------------------------------------------------------------
leaves = filters.flatten_conditions(chain)
check(len(leaves) == 4 and leaves[0]["metric_a"] == "trailing_pe" and leaves[-1]["type"] == "stage",
      "E3: flatten_conditions descends into a group")
check(filters.flatten_conditions([{"type": "any", "conditions": ["x", None]}]) == [], "E3: flatten skips non-dict members")
check(filters.leaf_metrics(cond("a", ">", 1)) == ["a"]
      and filters.leaf_metrics({"metric_a": "a", "compare_type": "metric", "metric_b": "b"}) == ["a", "b"]
      and filters.leaf_metrics(STAGE2) == ["stage"] and filters.leaf_metrics({"type": "rule", "rule_id": "r"}) == [],
      "E3: leaf_metrics")

rule = alerts.normalize_rule({"id": "s1", "name": "Scan A", "scope": "ALL", "conditions": [dict(ANY)], "enabled": True})
check(rule["conditions"] and rule["enabled"] is True, "E3: a rule made only of a group is a current-format rule, not the old-format stub")
rule2 = alerts.normalize_rule({"id": "s2", "name": "Scan B", "scope": "ALL", "conditions": [dict(STAGE2)], "enabled": True})
check(rule2["conditions"] and rule2["enabled"] is True, "E3: ...and so is one that starts with a Stage item")
check(alerts._metrics_used_in_conditions(chain) == ["trailing_pe", "rsi14_daily", "rs_weekly", "stage"],
      f"E3: the metrics a rule uses include a group's and Stage ({alerts._metrics_used_in_conditions(chain)})")
check(alerts._rule_references({"conditions": [ref_any]}) == {"r1"}, "E3: a rule reference inside a group is found")
nested = {"id": "x", "conditions": [{"type": "any", "conditions": [cond("expert_take", "==", "Hold"), cond("rs_weekly", ">", 1)]}]}
clean = {"id": "y", "conditions": [dict(ANY)]}
check(alerts.rules_using_prior_verdict([nested, clean]) == {"x"}, "E3: a prior-verdict metric inside a group taints the rule")
legs = alerts.dead_rule_legs([{"id": "d", "name": "Scan C", "enabled": True,
                               "conditions": [{"type": "any", "conditions": [cond("nope", ">", 1)]}]}], [{"ticker": "ACME", "rs_weekly": 1}])
check(any("nope" in str(p) for p in legs), f"E3: the dead-leg audit looks inside a group ({legs})")

# --- Q: quick_filters ------------------------------------------------------------------------------------
import itertools  # noqa: E402

import quick_filters as qf  # noqa: E402

a = qf.make_num("RSI-D", "rsi14_daily", ">", "60")[0]
b = qf.make_num("RS-W", "rs_weekly", ">", "10")[0]
c = qf.make_cat("Trend", "trend", ["Uptrend"])[0]
d = qf.make_ema("Price vs 10 WEMA", "ema10", "Above")[0]
e = qf.make_cat("Stage (S1-S4)", "stage", ["S2"], kind="stage")[0]
check(all(len(x.get("id", "")) == 8 and x.get("join") == "AND" for x in (a, b, c, d, e))
      and len({x["id"] for x in (a, b, c, d, e)}) == 5, "Q: every new spec carries a unique id and defaults to AND")


def J(spec, join):
    return dict(spec, join=join)


gr = qf.groups([a, J(b, "OR"), c, J(d, "OR"), J(e, "OR")])
check([[x["id"] for x in g] for g in gr] == [[a["id"], b["id"]], [c["id"], d["id"], e["id"]]], "Q: OR runs form groups, groups are ANDed")
check([len(g) for g in qf.groups([J(a, "OR"), b])] == [1, 1], "Q: the first spec's join is ignored")
check(qf.groups([]) == [] and qf.groups(None) == [], "Q: no specs, no groups")
check(qf.groups([{"kind": "num"}, {"kind": "num"}]) == [[{"kind": "num"}], [{"kind": "num"}]], "Q: a spec with no join reads as AND")

norm = qf.normalize_joins([J(b, "OR"), J(c, "OR"), J(d, "sideways")])
check([x["join"] for x in norm] == ["AND", "OR", "AND"], "Q: normalize_joins: first AND, OR kept, an odd join becomes AND")
_left = [x for x in [a, J(b, "OR"), c] if x["id"] != a["id"]]   # the panel's removal of the first row
check([x["join"] for x in qf.normalize_joins(_left)] == ["AND", "AND"],
      "Q: removing the first of [A, B(OR), C] leaves B first, reading AND, and C keeps its own join")
check(qf.normalize_joins([a, b])[0] is not a, "Q: normalize_joins returns copies")
cl = qf.clean_specs(["x", None, {"kind": "bogus"}, {"kind": "num", "metric": "m", "op": ">", "value": 1}, dict(a)])
check(len(cl) == 2 and all(len(x.get("id", "")) == 8 for x in cl) and cl[1]["id"] == a["id"], "Q: clean_specs drops non-specs and keeps / assigns ids")

# The panel and the chain it converts to must agree, for every join pattern.
ROW_POOL = []
for i, (rsi, rs, trend, close, e10, stg) in enumerate(itertools.product([40, 70], [5, 12], ["Uptrend", "Downtrend"], [10, 20],
                                                                        [15], ["S2 Advancing", "S3 Topping", None])):
    r = {"ticker": f"T{i}", "rsi14_daily": rsi, "rs_weekly": rs, "trend": trend, "last_close": close, "ema10": e10}
    if stg:
        r["stage"] = stg
    ROW_POOL.append(r)
ROW_POOL.append({"ticker": "EMPTY"})
mismatch = 0
checked = 0
pool = [a, b, c, d, e]
for n in (1, 2, 3, 4, 5):
    for subset in itertools.combinations(pool, n):
        for joins in itertools.product(["AND", "OR"], repeat=n - 1):
            specs = [subset[0]] + [J(sp, jn) for sp, jn in zip(subset[1:], joins)]
            chain = qf.to_conditions(specs)
            for row in ROW_POOL:
                checked += 1
                mismatch += qf.passes_all(row, specs) != filters.passes_filter_chain(row, chain)
check(mismatch == 0 and checked > 5000, f"Q: passes_all == passes_filter_chain(to_conditions) over {checked} combinations ({mismatch} differ)")

ch = qf.to_conditions([a, J(b, "OR"), c, d])
check(len(ch) == 3 and ch[0]["type"] == "any" and [x["metric_a"] for x in ch[0]["conditions"]] == ["rsi14_daily", "rs_weekly"]
      and ch[1] == {"metric_a": "trend", "operator": "in", "compare_type": "value", "value": ["Uptrend"], "logic": "AND"}
      and ch[2] == {"metric_a": "last_close", "operator": ">=", "compare_type": "metric", "metric_b": "ema10", "logic": "AND"},
      f"Q: to_conditions: a group is an any item, a lone spec a plain condition ({ch})")
check(qf.to_conditions([dict(d, side="Below")])[0]["operator"] == "<"
      and qf.to_conditions([e])[0] == {"type": "stage", "values": ["S2"], "logic": "AND"}
      and qf.to_conditions([]) == [], "Q: Below is <, Stage is a stage item, nothing is an empty chain")

check(qf.describe_all([e, J(a, "AND"), J(b, "OR"), c]) == "Stage (S1-S4) is S2 AND (RSI-D > 60 OR RS-W > 10) AND Trend is Uptrend",
      f"Q: describe_all ({qf.describe_all([e, J(a, 'AND'), J(b, 'OR'), c])!r})")
check(qf.describe_all([]) == "" and qf.describe_all([a]) == "RSI-D > 60", "Q: describe_all: none and one")

# --- S: Save as scan -----------------------------------------------------------------------------------
SCHED = {"type": "none", "days": list(alerts.DEFAULT_DAYS), "time_et": "21:00"}
specs = [e, J(a, "AND"), J(b, "OR")]
rule, err = qf.scan_rule(specs, "  Scan A ", "wl1", ["Other"], SCHED)
check(err is None and rule["name"] == "Scan A" and rule["scope"] == "wl1" and rule["enabled"] is True
      and rule["schedule"] == SCHED and rule["notify_mode"] == "incremental" and rule["color"] is None
      and len(rule["id"]) == 8 and rule["conditions"] == qf.to_conditions(specs),
      f"S: scan_rule builds a Scan-only rule with the converted conditions ({err})")
check(rule["schedule"] is not SCHED and rule["conditions"] is not qf.to_conditions(specs), "S: the schedule is copied, not shared")
for label, args in (("no filters", ([], "Scan A", "wl1", [], SCHED)), ("blank name", (specs, "   ", "wl1", [], SCHED)),
                    ("empty name", (specs, "", "wl1", [], SCHED)), ("duplicate", (specs, "scan a", "wl1", ["Scan A"], SCHED)),
                    ("duplicate with spaces", (specs, " Scan A ", "wl1", ["scan a"], SCHED))):
    r2, e2 = qf.scan_rule(*args)
    check(r2 is None and isinstance(e2, str) and e2, f"S: {label} is refused with a message ({e2!r})")
back = alerts.normalize_rule(dict(rule))
check(back["conditions"] == rule["conditions"] and back["schedule"]["type"] == "none" and back["enabled"] is True,
      "S: a saved scan loads back through the alert schema unchanged, still Scan only")
rows_ok = all(qf.passes_all(r, specs) == filters.passes_filter_chain(r, rule["conditions"]) for r in ROW_POOL)
check(rows_ok, "S: the saved scan selects exactly what the panel did (group + Stage)")
st_only, _ = qf.scan_rule([e], "Scan B", "ALL", [], SCHED)
check({r["ticker"] for r in ROW_POOL if filters.passes_filter_chain(r, st_only["conditions"])}
      == {r["ticker"] for r in ROW_POOL if str(r.get("stage") or "").startswith("S2")}, "S: a Stage-only scan matches S2 rows and not a blank Stage")

r3, e3 = qf.scan_rule(specs, "My  scan", "wl1", ["My scan"], SCHED)
check(r3 is None and e3, "S: a name that differs only in inner spaces or case is a duplicate too (owner-visible: two scans that look the same)")

print("FAILURES:", fails)
sys.exit(fails)
