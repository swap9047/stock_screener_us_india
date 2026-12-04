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

print("FAILURES:", fails)
sys.exit(fails)
