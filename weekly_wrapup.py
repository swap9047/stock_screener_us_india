"""
Weekly wrap-up: a Sunday digest over every enabled alert rule that has
conditions (eligible_rules) -- including "Scan only" rules.

Two parts, in this order:

  1. One table per selected alert -- ticker, the columns that alert's own
     conditions reference, and Wk (weeks since that ticker entered the
     alert's list; 0 = entered this week).
  2. A cross-alert roll-up -- ticker, how many of the selected alerts it
     appears in, and which alert numbers. Sorted most-active first.

This is a STATUS report, not a history report: it evaluates the selected
rules against the current snapshot (on Sunday evening that's Friday's close)
rather than replaying what fired during the week. The only historical
element is Wk, and that comes from weekly_wrapup_state.json.

Why a dedicated state file rather than reusing alert_state.json: that file
is never written for "Scan only" rules and is only updated for rules that
were due that day -- so its last_triggered_date would be blank or wrong for
a large share of rows here. (Both files are committed to the data repo now;
alert_state.json used to live only in the Actions cache.)

Pure logic only -- no Streamlit, no network -- so app.py (on-demand,
read-only) and weekly_wrapup_check.py (scheduled, authoritative) share one
implementation. This mirrors the alerts.py / alert_check.py split.

STATE OWNERSHIP: build_wrapup never mutates state. Only advance_state
writes, and only weekly_wrapup_check.py calls it. Running the report from
the app any number of times, on any day, cannot move a counter.
"""

import json
import os
from datetime import date, datetime

from alerts import (
    _applicable_tickers,
    _format_cell,
    _metrics_used_in_conditions,
    _scope_label,
    chunked_line_messages,
    chunked_table_messages,
    compute_rule_truth,
    escape_markdown,
)
from filters import describe_chain, flatten_conditions

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
WRAPUP_STATE_FILE = os.path.join(SCRIPT_DIR, "weekly_wrapup_state.json")


# --- State ---------------------------------------------------------------
# {"last_run": "YYYY-MM-DD",
#  "entries": {"<rule_id>:<TICKER>": {"entered": "YYYY-MM-DD"}}}
#
# advance_state PRUNES any key that didn't match in the current run, so
# "key present in state" means exactly "was present at the previous
# authoritative run". That makes the continuity test trivial -- key present
# keeps its entered date, key absent starts a fresh one -- and it's what
# makes a ticker that falls off and later returns correctly read 0 again
# rather than resuming its old tenure.


def load_wrapup_state():
    if not os.path.exists(WRAPUP_STATE_FILE):
        return {"last_run": None, "entries": {}}
    try:
        with open(WRAPUP_STATE_FILE) as f:
            raw = json.load(f)
    except (json.JSONDecodeError, OSError):
        # A corrupted state file must not take the whole digest down -- the
        # report is still fully correct without it, every ticker just reads
        # as newly entered.
        return {"last_run": None, "entries": {}}
    if not isinstance(raw, dict):
        return {"last_run": None, "entries": {}}
    entries = raw.get("entries")
    if not isinstance(entries, dict):
        entries = {}
    return {"last_run": raw.get("last_run"), "entries": entries}


def save_wrapup_state(state):
    # atomic_write_json, not a bare open(): a cancelled workflow landing mid-dump
    # leaves a torn file, and commit-data (if: always()) then pushes it to the
    # data repo. load_wrapup_state falls back to empty, so the damage is "every
    # Wk counter resets", not a crash -- still worth not doing.
    from json_store import atomic_write_json
    atomic_write_json(WRAPUP_STATE_FILE, state, sort_keys=True)


def _parse_date(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def _weeks_since(entered, run_date):
    """Weeks between two dates, rounded to the nearest whole week.

    Integer-days arithmetic rather than ISO weeks so a scheduler delay of a few
    hours can never jump the counter -- but ROUNDED, not floored. The run date
    is the run's ET date, which is Sunday when the job lands on time and Monday
    when GitHub starts it late (the usual case), so consecutive runs can be 6
    or 8 days apart. Floored, a ticker stamped by a Monday run and read by the
    next Sunday's read 0 after a full week in the list. (days + 3) // 7 puts 6,
    7 and 8 days all at 1."""
    entered_d = _parse_date(entered)
    if entered_d is None:
        return 0
    return max(0, ((run_date - entered_d).days + 3) // 7)


# --- Rule selection ------------------------------------------------------


def is_eligible(rule):
    """Selectable for the wrap-up: enabled and actually has conditions.
    Deliberately includes "Scan only" rules (schedule.type == "none") -- the
    wrap-up is exactly where a rule too noisy for a daily Discord ping still
    earns its keep."""
    return bool(rule.get("enabled", True)) and bool(rule.get("conditions"))


def eligible_rules(rules):
    return [r for r in rules if is_eligible(r)]


# --- Columns -------------------------------------------------------------


def wrapup_columns(rule, rules_by_id):
    """The columns to show for one alert, as (kind, keys).

    kind == "metric": the metrics the rule's conditions compare (the normal
    case). kind == "rule": the alerts it references, one Yes/No column each.

    The second case exists because _metrics_used_in_conditions returns []
    for a rule built purely out of other rules (rule-type conditions carry
    no metric_a), which would render as a bare ticker list with nothing to
    read. For such a rule the referenced alerts ARE its "columns used"."""
    metrics = _metrics_used_in_conditions(rule.get("conditions", []))
    if metrics:
        return "metric", metrics

    refs, seen = [], set()
    for cond in flatten_conditions(rule.get("conditions", [])):
        rid = cond.get("rule_id")
        if cond.get("type") == "rule" and rid and rid not in seen:
            seen.add(rid)
            refs.append(rid)
    return "rule", refs


def _column_labels(kind, keys, metric_labels, rules_by_id):
    if kind == "metric":
        # Wrap Scans is display-only, so it is not in the filterable labels; a {"type": "wrap_scan"} rule reads it.
        return [metric_labels.get(k) or {"wrap_scans": "Wrap Scans"}.get(k, k) for k in keys]
    return [(rules_by_id.get(k, {}).get("name") or k) for k in keys]


def _column_values(kind, keys, ticker, row, rule_truth):
    if kind == "metric":
        return [_format_cell(k, row.get(k)) for k in keys]
    return ["Yes" if rule_truth.get(k, {}).get(ticker) else "No" for k in keys]


# --- Build ---------------------------------------------------------------


def build_wrapup(rules, snapshot_results, state, metric_labels=None,
                 registry=None, run_date=None, as_of=None):
    """The whole report as a plain dict, so app.py can render it as tables
    and weekly_wrapup_check.py can render it as Discord text from the exact
    same numbers.

    PURE: `state` is read, never written. Callers that want the tenure
    counters to advance must call advance_state explicitly.

    `rules` must be the COMPLETE ruleset (not just the selected ones) so
    rule->rule references resolve even when the referenced rule isn't itself
    in the wrap-up -- same contract as alerts.evaluate_and_fire.
    """
    metric_labels = metric_labels or {}
    registry = registry or {}
    run_date = run_date or date.today()
    entries = state.get("entries", {})

    # Build rule_number_map exactly as the dashboard does so numbers are consistent.
    all_enabled = [r for r in rules if r.get("enabled", True) and r.get("conditions")]
    rule_number_map = {r["id"]: i + 1 for i, r in enumerate(all_enabled)}
    chosen = eligible_rules(rules)
    
    rules_by_id = {r["id"]: r for r in rules}
    rule_truth, cycle_ids = compute_rule_truth(rules, snapshot_results)
    rows_by_ticker = {r["ticker"]: r for r in snapshot_results}

    alerts_out = []
    # ticker -> {"nums": [...], "weeks": [...], "market": ...}
    per_ticker = {}

    for rule in chosen:
        num = rule_number_map[rule["id"]]
        kind, keys = wrapup_columns(rule, rules_by_id)
        labels = _column_labels(kind, keys, metric_labels, rules_by_id)
        headers = ["Ticker", "Watchlist"] + labels + ["Wk"]

        rows, tickers, weeks = [], [], {}
        for ticker in _applicable_tickers(rule, snapshot_results):
            if not rule_truth.get(rule["id"], {}).get(ticker):
                continue
            row = rows_by_ticker.get(ticker)
            if row is None:
                continue

            entry = entries.get(f"{rule['id']}:{ticker}")
            wk = _weeks_since(entry.get("entered"), run_date) if entry else 0

            market_key = row.get("market", "")
            watchlist = registry.get(market_key, {}).get("label", market_key)
            rows.append([ticker, watchlist]
                        + _column_values(kind, keys, ticker, row, rule_truth)
                        + [str(wk)])
            tickers.append(ticker)
            weeks[ticker] = wk

            agg = per_ticker.setdefault(ticker, {"nums": [], "weeks": [], "market": watchlist})
            agg["nums"].append(num)
            agg["weeks"].append(wk)

        alerts_out.append({
            "num": num,
            "rule_id": rule["id"],
            "name": rule.get("name") or "(unnamed)",
            "scope_label": _scope_label(rule.get("scope")),
            "scan_only": rule.get("schedule", {}).get("type") == "none",
            "column_kind": kind,
            "headers": headers,
            "rows": rows,
            "tickers": tickers,
            "weeks": weeks,
            # Human-readable condition summary, e.g. "10 WEMA > 40 WEMA AND RSI > 45".
            # metric_labels is {internal_key: display_label}, as expected by describe_chain.
            "description": describe_chain(
                rule.get("conditions", []),
                metric_labels or {},
                rules_by_id,
            ),
        })

    # Most active first; ties broken by longest-standing, so a name that has
    # been sitting in its alerts for months outranks one that arrived today.
    rollup = sorted(
        (
            {
                "ticker": t,
                "market": agg["market"],
                "count": len(agg["nums"]),
                "alert_nums": agg["nums"],
                "oldest_weeks": max(agg["weeks"]),
            }
            for t, agg in per_ticker.items()
        ),
        key=lambda d: (-d["count"], -d["oldest_weeks"], d["ticker"]),
    )

    return {
        "run_date": run_date.isoformat(),
        "as_of": as_of,
        "state_last_run": state.get("last_run"),
        "alerts": alerts_out,
        "rollup": rollup,
        "cycle_ids": cycle_ids,
        "total_stocks": len(per_ticker),
    }


def advance_state(state, wrapup, run_date=None, unjudged=None):
    """The ONLY writer of tenure. Returns a new state dict -- keeps the
    entered date for every ticker already present, stamps run_date on every
    newly present one, and drops everything that didn't match this run.

    `unjudged` is the tickers still in a watchlist that had NO ROW this run
    (Yahoo returned nothing for them): they could not match or fail anything,
    so their entries for the rules in this wrap-up are carried over as they
    are. Dropping them reset "weeks in the list" to 0 for a stock that missed
    one Sunday's fetch. The daily alerts keep their state the same way
    (alerts.prune_state: membership, not tonight's rows).

    Call this exactly once per authoritative (scheduled) run, and only after
    the digest has actually been delivered -- advancing on a run nobody
    received would silently rebase every counter with no way to recover the
    old dates."""
    run_date = run_date or date.today()
    prev = state.get("entries", {})
    entries = {}
    for alert in wrapup["alerts"]:
        for ticker in alert["tickers"]:
            key = f"{alert['rule_id']}:{ticker}"
            existing = prev.get(key)
            entries[key] = {
                "entered": existing.get("entered") if existing else run_date.isoformat()
            }
    if unjudged:
        rule_ids = {alert["rule_id"] for alert in wrapup["alerts"]}
        unjudged = set(unjudged)
        for key, value in prev.items():
            rule_id, _, ticker = key.partition(":")
            if key not in entries and rule_id in rule_ids and ticker in unjudged:
                entries[key] = value
    return {"last_run": run_date.isoformat(), "entries": entries}


# --- Discord rendering ---------------------------------------------------


def _pretty_date(iso):
    d = _parse_date(iso)
    return d.strftime("%a %d %b %Y") if d else (iso or "—")


def build_discord_messages(wrapup, limit=1900):
    """Header + legend, then one table per alert, then the roll-up -- each a
    separate Discord message so a big week can't blow the size limit by
    being joined into one blob (same reasoning as alert_check.py)."""
    if not wrapup["alerts"]:
        return []

    header = [f"**📅 Weekly wrap-up — {_pretty_date(wrapup['run_date'])}**"]
    matched = [a for a in wrapup["alerts"] if a["rows"]]
    header.append(
        f"{len(wrapup['alerts'])} alert(s) · {wrapup['total_stocks']} stock(s) · "
        f"Wk 0 = entered this week"
    )
    header.append("")
    for a in wrapup["alerts"]:
        suffix = "" if a["rows"] else " — no matches"
        header.append(
            f"**{a['num']}.** {escape_markdown(a['name'])} — {a['scope_label']} "
            f"({len(a['rows'])}){suffix}"
        )
    if wrapup["rollup"]:
        header.append("")
        header.append(f"🔥 Most active stocks summary follows at the end ↓")

    # The header grows by one line per eligible rule and used to be emitted with
    # no length check at all -- ~59 chars per rule, so it crosses Discord's 2000
    # cap somewhere around 34 rules (sooner with long names). That mattered more
    # than it looks: this is messages[0] of a send_discord_batch, which stops at
    # the first failure, so an oversized header dropped the ENTIRE wrap-up and
    # weekly_wrapup_check.py then skipped advance_state -- freezing the Wk
    # counters silently, week after week.
    messages = chunked_line_messages("\n".join(header), limit=limit)

    for a in matched:
        # Title line: alert name + scope
        title = f"**{a['num']}. {escape_markdown(a['name'])}** — {a['scope_label']}"
        # Append the human-readable condition description so Discord readers
        # know what each alert is actually checking for (e.g. "10 WEMA > 40 WEMA").
        desc = a.get("description", "").strip()
        if desc:
            title += f"\n_{desc}_"
        messages.extend(chunked_table_messages(title, a["headers"], a["rows"], limit=limit))

    if wrapup["rollup"]:
        rows = [
            [r["ticker"], r["market"], str(r["count"]),
             ",".join(str(n) for n in r["alert_nums"]), str(r["oldest_weeks"])]
            for r in wrapup["rollup"]
        ]
        messages.extend(chunked_table_messages(
            "**🔥 Most active stocks** — across the alerts above",
            ["Ticker", "Watchlist", "# Alerts", "Alerts#", "Oldest Wk"],
            rows,
            limit=limit,
        ))

    return messages
