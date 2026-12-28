"""
Alert rule engine shared by app.py (rule builder + preview) and
alert_check.py (the scheduled background checker that sends Discord alerts).

Rule schema (alerts_config.json):
[
  {
    "id": "a1b2c3",
    "name": "Stage 2 breakout",           # optional display label
    "scope": "ALL" | "<any registered market key>" | "<TICKER>",
    "conditions": [
        {"metric_a": "ema10", "operator": ">", "compare_type": "value", "value": 40},
        {"metric_a": "rsi14_daily", "operator": ">", "compare_type": "value", "value": 45, "logic": "OR"}
    ],
    "enabled": true
  }
]

Conditions use the exact same structure as the per-market custom filter
builder on the watchlist tabs (see filters.py): any metric can be compared
to another metric or to a fixed value, and multiple conditions chain
left-to-right with a per-condition AND/OR (e.g. cond1 AND cond2 AND cond3 OR
cond4). This module reuses filters.passes_filter_chain, so alert conditions
and watchlist filters always evaluate identically.

Each rule carries a "notify_mode" (see NOTIFY_MODES) deciding what it reports:

  "incremental" (the default, and what every rule did before this key existed)
    is edge-triggered via alert_state.json -- an alert fires once when the
    combined condition transitions from false to true, then stays silent until
    it exits and re-enters (one Discord ping per new occurrence, not one every
    single day the condition remains true).
  "full" reports every ticker matching right now, so it pings on every due run
    while anything matches -- a daily status report rather than a change feed.

Both modes keep alert_state.json up to date; only incremental reads it to
decide what to send. See evaluate_and_fire.
"""

import json
import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from filters import (passes_filter_chain, describe_chain_with_values, migrate_condition_keys,
                     flatten_conditions, leaf_metrics)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
RULES_FILE = os.path.join(SCRIPT_DIR, "alerts_config.json")
STATE_FILE = os.path.join(SCRIPT_DIR, "alert_state.json")
DISCORD_CONFIG_FILE = os.path.join(SCRIPT_DIR, "discord_config.json")

SCOPE_LABELS = {"ALL": "All watchlist", "US": "US watchlist", "INDIA": "India watchlist"}

# Alerts-column number color, per rule -- "green"/"red"/None (unset, renders
# plain). Reuses the exact hex values already used for the Sentiment
# column's Bullish/Bearish styling (app.py's _fundamentals_cell), so the
# color language is consistent across the app rather than a new palette.
RULE_COLOR_HEX = {"green": "#00C853", "red": "#FF5252"}


def _scope_label(scope):
    """Human-readable label for a rule's scope: "All watchlist", "<market
    label> watchlist" for any registered market (falls back to the raw key
    if the registry lookup fails for any reason), or the scope itself (a
    single ticker symbol)."""
    if scope == "ALL":
        return SCOPE_LABELS["ALL"]
    try:
        from stock_data import load_markets_registry
        registry = load_markets_registry()
        if scope in registry:
            return f"{registry[scope]['label']} watchlist"
    except Exception:
        pass
    return SCOPE_LABELS.get(scope, scope)

# --- Per-rule scheduling -----------------------------------------------
# Each rule carries a "schedule" dict: {"type": "scheduled"|"none", "days":
# [...], "time_et": "HH:00"}. "none" means the rule is a scan-only rule --
# never sent to Discord, but still usable as a watchlist filter (see
# app.py's "Filter by Saved Scans / Alerts").
#
# ALLOWED_HOURS must always match EXACTLY the slot(s) daily-alerts.yml's gate
# acts on -- currently just 9:00 PM ET, once/day. The workflow wakes hourly, but
# the slot gate only lets one run per 21:00 ET slot through, so an hour this list
# offered without a matching slot would silently never fire. To add an alert
# time, add it here AND to the gate's `slots` input (see daily-alerts.yml).
# normalize_schedule() clamps any invalid/unsupported hour to the nearest
# allowed one, so a stale or corrupted schedule can never silently hold up
# a rule.
DAY_CODES = ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]
DAY_LABELS = {"MON": "Mon", "TUE": "Tue", "WED": "Wed", "THU": "Thu", "FRI": "Fri", "SAT": "Sat", "SUN": "Sun"}
DEFAULT_DAYS = ["MON", "TUE", "WED", "THU", "FRI"]
ALLOWED_HOURS = [21]  # 9:00 PM ET -- the only hour the workflow runs at
HOUR_LABELS = {21: "9:00 PM"}


def normalize_schedule(sched):
    """Coerce any schedule dict (missing, partial, or malformed) into a
    valid {"type", "days", "time_et"} dict, where time_et is always a valid
    0-23 hour. Idempotent -- any out-of-range/garbled hour gets clamped to
    the nearest workflow-supported hour, so a corrupted or stale schedule can
    never silently break a rule. ALLOWED_HOURS must match the GitHub Actions
    cron wakeup hour(s); currently that means 9:00 PM ET only."""
    if not isinstance(sched, dict):
        sched = {}

    stype = sched.get("type", "scheduled")
    if stype not in ("scheduled", "none"):
        stype = "scheduled"

    days = sched.get("days")
    if not isinstance(days, list) or not days:
        days = list(DEFAULT_DAYS)
    else:
        days = [d.upper() for d in days if isinstance(d, str) and d.upper() in DAY_CODES]
        if not days:
            days = list(DEFAULT_DAYS)

    time_et = sched.get("time_et", "21:00")
    hour = 21
    if isinstance(time_et, str) and ":" in time_et:
        h, _, _m = time_et.partition(":")
        if h.isdigit() and 0 <= int(h) < 24:
            hour = int(h)
    if hour not in ALLOWED_HOURS:
        hour = min(ALLOWED_HOURS, key=lambda a: abs(a - hour))
    time_et = f"{hour:02d}:00"

    return {"type": stype, "days": days, "time_et": time_et}


# --- Notify mode ---------------------------------------------------------
# Whether a rule reports only what is NEW (edge-triggered) or everything that
# currently matches. See evaluate_and_fire for the semantics.
#
# "incremental" is the default and is what every rule did before this existed,
# so a rule saved without the key keeps its old behaviour -- normalize_rule
# setdefaults it rather than requiring a migration pass over alerts_config.json.
NOTIFY_MODES = ("incremental", "full")
NOTIFY_MODE_LABELS = {
    "incremental": "Incremental (only what's new)",
    "full": "Full (everything matching, every run)",
}


def notify_mode(rule):
    """A rule's notify mode, normalized. Anything unrecognised -- a missing key,
    a hand-edited typo -- reads as "incremental", the quieter of the two: a
    garbled value must not silently turn a rule into a daily ping."""
    mode = (rule or {}).get("notify_mode")
    return mode if mode in NOTIFY_MODES else "incremental"


def describe_notify_mode(rule):
    """Short marker for the rule list. Only "full" gets one -- incremental is
    the default and marking every rule would be noise."""
    return "🔁 Full" if notify_mode(rule) == "full" else ""


def describe_schedule(rule):
    sched = rule.get("schedule", {})
    if sched.get("type") == "none":
        return "🔍 Scan Only"
    days = sched.get("days", DEFAULT_DAYS)
    days_str = ", ".join(DAY_LABELS.get(d, d) for d in days)
    time_et = sched.get("time_et", "21:00")
    return f"🔔 {days_str} @ {time_et} ET"


# There is deliberately NO hour-of-day window in is_rule_due. There used to be
# one, `hour_diff <= DUE_TOLERANCE_HOURS` with DUE_TOLERANCE_HOURS = 22, billed
# as a +/-1h tolerance for scheduler delay -- but hour_diff is a distance on a
# 24h circle, so it maxes out at 12 and the test was always true. It gated
# nothing (a Monday 21:00 rule was "due" at 09:00, 13:00 and 21:00). Removed
# rather than repaired: GitHub starts these runs hours late (~01:45-02:15 ET in
# Sept 2026 for a 21:15 cron), so a real window would drop whole days. What does
# the gating: the day-of-week check here (with the past-midnight / Saturday
# rollback), plus .github/actions/slot-gate, which owns "once per slot" for the
# workflow. The old cron_schedule argument -- which rejected the cron line
# belonging to the other DST season -- is gone with those cron pairs: when
# GitHub fired only the EST line on 2026-09-14, it rejected the run and that
# day's alerts never went out.


def is_rule_due(rule, et_now=None):
    """Is this rule due for the slot this run belongs to? Compares the rule's
    schedule against `et_now` (a tz-aware America/New_York datetime;
    defaults to the current time). Matches on day-of-week only, and the day is
    the SLOT's, not the run's: the most recent occurrence of the rule's hour at
    or before now. The slot gate lets a run do a slot's work up to 22 h after
    it, so the two must agree on which day is being judged. No hour-of-day
    window, and no cron-season test: the gate owns "once per slot" (see the
    note above). ALLOWED_HOURS keeps the app's schedule picker aligned with the
    slots the gate acts on."""
    sched = rule.get("schedule", {})
    if sched.get("type") == "none":
        return False

    if et_now is None:
        from datetime import datetime
        try:
            import zoneinfo
            et_tz = zoneinfo.ZoneInfo("America/New_York")
        except Exception:
            # Practically unreachable: GitHub Actions runs Python 3.11+,
            # where zoneinfo is stdlib. No safe fixed-offset fallback
            # exists here (it would be wrong by an hour half the year),
            # so if this ever triggers, treat nothing as due rather than
            # guess.
            return False
        et_now = datetime.now(et_tz)

    time_et = sched.get("time_et", "21:00")
    try:
        rule_hour = int(time_et.split(":")[0])
    except Exception:
        rule_hour = 21

    # The slot this run belongs to: today's occurrence of the rule's hour if it
    # has passed, else yesterday's -- the same choice slot_gate.latest_slot
    # makes. This replaces two rollbacks written for a weekday-only schedule (a
    # Saturday run counted as Friday; a run before 06:00 as the previous day).
    # Those disagreed with the gate whenever a run started more than ~9 h late,
    # and always on Saturday: a Saturday-only rule could fire only when its run
    # landed after midnight, and every Monday-morning wakeup judged Sunday's
    # slot as Monday, so Mon-Fri rules were evaluated twice on Mondays.
    from datetime import timedelta
    slot_day = et_now.date() if et_now.hour >= rule_hour else (et_now - timedelta(days=1)).date()

    day_code = DAY_CODES[slot_day.weekday()]
    allowed_days = sched.get("days", DEFAULT_DAYS)
    if day_code not in allowed_days:
        return False

    return True



def normalize_rule(rule):
    """Upgrade older rule formats to the current metric-comparison schema.
    Idempotent. Older formats used preset event/threshold metrics (e.g.
    "cross_below_10wema") that have no equivalent here -- those rules are
    kept (so nothing silently disappears) but disabled with empty
    conditions, so you can see them and re-add with the new condition
    builder."""
    conditions = rule.get("conditions")

    def _is_current_condition(cond):
        # Current-format conditions are metric comparisons (metric_a present)
        # OR references to another alert ({"type": "rule", "rule_id": ...},
        # which intentionally has no metric_a).
        # The composite "any" / "stage" items (owner, 2026-12-04) are current format too, or a scan saved from
        # the Filters panel whose first item is one would be turned into the disabled "old rule format" stub.
        return "metric_a" in cond or cond.get("type") in ("rule", "any", "stage", "wrap_scan")

    is_current_format = (conditions is not None
                         and (len(conditions) == 0 or _is_current_condition(conditions[0])))
    if is_current_format:
        migrate_condition_keys(conditions)
        rule.setdefault("name", "")
        rule.setdefault("scope", "ALL")
        rule.setdefault("enabled", True)
        # Opt-in to the Sunday weekly wrap-up digest (weekly_wrapup.py).
        # Independent of "enabled" and of schedule.type -- a "Scan only" rule
        # that never pings Discord daily can still be in the weekly digest.
        rule.setdefault("weekly_wrapup", False)
        # Alerts-column number color -- "green"/"red"/None. None is a real,
        # distinct state (renders unstyled, sorts between green and red),
        # not "not yet migrated" -- so this is a plain setdefault, same as
        # the fields above, not a value that needs further normalizing.
        rule.setdefault("color", None)
        # Only what's new (the behaviour every rule had before this key
        # existed), or everything currently matching -- see NOTIFY_MODES.
        # setdefault, so an existing alerts_config.json needs no migration.
        rule["notify_mode"] = notify_mode(rule)
        rule["schedule"] = normalize_schedule(rule.get("schedule"))
        return rule
    return {
        "id": rule.get("id"),
        "name": rule.get("name") or "(old rule format — please re-add)",
        "scope": rule.get("scope", "ALL"),
        "conditions": [],
        "enabled": False,
        "weekly_wrapup": False,
        "notify_mode": "incremental",
        "schedule": normalize_schedule(None),
    }


def load_rules():
    """Every rule, upgraded to the current schema. Raises
    json_store.DataFileError if alerts_config.json exists but will not parse --
    rules are user data, and returning [] would render an empty Alert Rules tab
    whose next save would overwrite the real file (see read_json_strict)."""
    # json_store, not stock_data: importing stock_data pulls in numpy/pandas/
    # yfinance, and daily-alerts.yml's gate job installs only `requests`. That
    # import chain is what broke the gate -- and with it every alert -- see
    # json_store's module docstring. The other stock_data imports in this file
    # are inside functions the gate never calls.
    from json_store import read_json_strict
    raw = read_json_strict(RULES_FILE, [])
    return [normalize_rule(r) for r in (raw or [])]


def save_rules(rules):
    from json_store import atomic_write_json
    atomic_write_json(RULES_FILE, rules)


def load_state_status():
    """(state, trusted) for the edge-trigger dedup state.

    `trusted` is False whenever we have NO reliable record of what has already
    fired -- the file is missing, unreadable, or not a JSON object. All three
    mean the same thing to an edge-triggered check, and the caller must seed
    rather than send: evaluating against {} treats every currently-true
    rule x ticker as a fresh false->true transition and posts the lot.

    That distinction used to live only in alert_check.py, as
    `seeding = not os.path.exists(STATE_FILE)` -- so a TORN file (which exists)
    sailed past the guard with an empty state and flooded Discord, while this
    function printed "this run seeds state and sends nothing". The file is
    committed to the data repo now, so a truncated blob reaches every later run.
    Returning the reason here is what keeps the two in step.

    Still guarded rather than loud, unlike load_rules: this file is
    regenerable, and blocking the whole alert run over a torn dedup file would
    be the worse failure. Same reasoning as weekly_wrapup.load_wrapup_state."""
    if not os.path.exists(STATE_FILE):
        return {}, False
    try:
        with open(STATE_FILE) as f:
            state = json.load(f)
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as e:
        print(f"WARNING: {os.path.basename(STATE_FILE)} is unreadable ({e}) -- "
              "treating it as absent; this run seeds state and sends nothing.")
        return {}, False
    if not isinstance(state, dict):
        print(f"WARNING: {os.path.basename(STATE_FILE)} is not a JSON object -- "
              "treating it as absent; this run seeds state and sends nothing.")
        return {}, False
    return state, True


def load_state():
    """The edge-trigger dedup state, or {} when it is missing or unreadable.
    Callers that decide whether to SEND must use load_state_status() instead --
    {} on its own cannot tell "nothing has fired yet" from "we lost the record"."""
    return load_state_status()[0]


def save_state(state):
    from json_store import atomic_write_json
    atomic_write_json(STATE_FILE, state)


def prune_state(state, rules, watchlists):
    """A copy of `state` without keys for rules that no longer exist or tickers
    that are in no watchlist. Keys are "<rule_id>:<ticker>".

    evaluate_and_fire only ever adds and updates keys, so a deleted rule or a
    removed ticker left its entry behind for good. Mostly dead weight -- but a
    ticker removed while a rule was TRUE for it kept was_active=True, so when
    it was added back later and the rule was still true, the edge trigger saw
    no transition and never announced it.

    Membership comes from the watchlists, NOT from the rows fetched this run:
    a ticker Yahoo failed to return tonight is still in a watchlist, keeps its
    state, and so cannot re-fire tomorrow as if it were new. A disabled rule
    keeps its state too, for the same reason when it is re-enabled."""
    rule_ids = {r.get("id") for r in rules or []}
    members = {t for tickers in (watchlists or {}).values() for t in tickers}
    out = {}
    for key, value in (state or {}).items():
        rule_id, _, ticker = key.partition(":")
        if rule_id in rule_ids and ticker in members:
            out[key] = value
    return out


def dead_rule_legs(rules, rows):
    """Human-readable warnings for enabled rules with a leg that cannot match
    on this data, so the nightly log says so instead of the rule just looking
    quiet. passes_filter fails closed on a missing value by design; this is
    the visibility that choice was missing.

      - a metric no row carries at all (a renamed or retired key);
      - a metric every row carries as None (computed nowhere with this data);
      - a reference to a rule that is disabled or does not exist, which
        compute_rule_truth resolves to False.

    Disabled rules are not audited -- they cannot fire anyway."""
    rows = rows or []
    carried = {}
    for row in rows:
        for k, v in row.items():
            carried[k] = carried.get(k, False) or v is not None
    by_id = {r.get("id"): r for r in rules or []}
    out = []
    for rule in rules or []:
        if not rule.get("enabled", True) or not rule.get("conditions"):
            continue
        name = rule.get("name") or rule.get("id")
        problems = []
        for cond in flatten_conditions(rule["conditions"]):
            if cond.get("type") == "rule":
                ref = cond.get("rule_id")
                target = by_id.get(ref)
                if target is None:
                    problems.append(f"references rule {ref}, which does not exist")
                elif not target.get("enabled", True) or not target.get("conditions"):
                    problems.append(f"references rule {ref} ({target.get('name') or ref}), which is disabled")
                continue
            metrics = leaf_metrics(cond)
            for m in metrics:
                if not m or not rows:
                    continue
                if m not in carried:
                    problems.append(f"uses {m}, which no row carries")
                elif not carried[m]:
                    problems.append(f"uses {m}, which is empty on every row")
        if problems:
            out.append(f'Rule "{name}": ' + "; ".join(dict.fromkeys(problems)))
    return out


def load_discord_webhook():
    """Checks, in order: DISCORD_WEBHOOK_URL env var (for headless runs like
    GitHub Actions), then discord_config.json (local Streamlit runs).
    The Streamlit app also checks st.secrets first (see app.py)."""
    env_url = os.environ.get("DISCORD_WEBHOOK_URL")
    if env_url:
        return env_url
    if not os.path.exists(DISCORD_CONFIG_FILE):
        return None
    try:
        with open(DISCORD_CONFIG_FILE) as f:
            cfg = json.load(f)
        return cfg.get("webhook_url") or None
    except Exception:
        return None


def _applicable_tickers(rule, snapshot_results):
    """snapshot_results rows must carry a "market" key (its watchlist's
    stable key -- see stock_data.load_markets_registry()) so a scope of
    "<market key>" can be resolved to every ticker in that watchlist."""
    from stock_data import load_markets_registry

    # Deduplicated, in first-seen order. A ticker filed under several watchlists
    # gets one row PER WATCHLIST (stock_data.fetch_all_markets gives each market
    # its own copy so one market's tags can't leak into another's), and the
    # judging jobs flatten per_market straight back into this list -- so an
    # ALL-scope rule saw the same ticker two or three times. 21 of 122 tickers
    # are in two or more watchlists, five in three.
    #
    # It was invisible while every rule was edge-triggered: the second pass reads
    # the state the first pass just wrote, sees was_active already True, and
    # reports nothing. A notify_mode="full" rule reports every match on every
    # run, so it listed the ticker once per watchlist in its Discord table.
    #
    # Deduplicating HERE rather than in fetch_all_markets on purpose: that
    # function's `combined` is what carries custom columns, notes/flags and the
    # AI fields onto the row dicts, so dropping copies there would leave the
    # other watchlists' rows without them -- and it would not even fix this,
    # since alert_check and weekly_wrapup_check rebuild the flat list from
    # per_market themselves.
    def _unique(tickers):
        seen, out = set(), []
        for t in tickers:
            if t not in seen:
                seen.add(t)
                out.append(t)
        return out

    scope = rule.get("scope", "ALL")
    if scope == "ALL":
        return _unique(r["ticker"] for r in snapshot_results)
    if scope in load_markets_registry():
        return _unique(r["ticker"] for r in snapshot_results if r.get("market") == scope)
    return [scope] if any(r["ticker"] == scope for r in snapshot_results) else []


def _rule_references(rule):
    """rule_ids this rule references via rule-type conditions ({"type":
    "rule", "rule_id": ...}), as a set."""
    return {
        c.get("rule_id")
        for c in flatten_conditions(rule.get("conditions", []))
        if c.get("type") == "rule" and c.get("rule_id")
    }


def _find_cycle_rule_ids(rules_by_id):
    """Rule ids that participate in a circular reference (self-reference or a
    strongly connected component of size > 1), via Tarjan's SCC. These are
    the ones compute_rule_truth resolves to non-matching."""
    refs = {rid: _rule_references(rule) for rid, rule in rules_by_id.items()}
    index, lowlink = {}, {}
    on_stack = set()
    stack = []
    sccs = []

    def strongconnect(v):
        index[v] = lowlink[v] = len(index)
        stack.append(v)
        on_stack.add(v)
        for w in refs.get(v, ()):
            if w not in rules_by_id:
                continue
            if w not in index:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], index[w])
        if lowlink[v] == index[v]:
            comp = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                comp.append(w)
                if w == v:
                    break
            sccs.append(comp)

    for v in rules_by_id:
        if v not in index:
            strongconnect(v)

    return {
        rid
        for comp in sccs
        for rid in comp
        if len(comp) > 1 or rid in refs.get(rid, ())
    }


def compute_rule_truth(all_rules, snapshot_results):
    """Which enabled rules are currently true for which ticker, resolving
    rule->rule references ({"type": "rule", "rule_id": ...} conditions) to a
    fixed point.

    Returns (rule_truth, cycle_ids) where rule_truth is
    {rule_id: {ticker: bool}} and cycle_ids is the set of rule ids involved in
    a circular reference.

    Conditions are monotone (AND/OR, no negation), so iterating from the empty
    map converges to the LEAST fixed point -- which is exactly the chosen
    cycle policy: a rule-reference caught inside a cycle resolves to False
    (non-matching) while the rule's other conditions still evaluate normally.
    No infinite loop is possible: each pass is monotone and #passes is capped.

    A referenced rule is evaluated against its own scope (_applicable_tickers)
    on the current snapshot, so a reference to a rule scoped to a different
    watchlist is simply False for tickers outside its scope."""
    enabled = [r for r in all_rules if r.get("enabled", True) and r.get("conditions")]
    by_id = {r["id"]: r for r in enabled}
    if not by_id:
        return {}, set()

    rows_by_ticker = {r["ticker"]: r for r in snapshot_results}

    rule_truth = {}
    max_iter = len(by_id) + 1
    for _ in range(max_iter):
        changed = False
        for rid, rule in by_id.items():
            prev = rule_truth.get(rid)
            new_vals = {}
            for t in _applicable_tickers(rule, snapshot_results):
                row = rows_by_ticker.get(t)
                if not row:
                    continue
                v = passes_filter_chain(row, rule["conditions"], rule_truth)
                new_vals[t] = v
                if prev is None or prev.get(t) != v:
                    changed = True
            rule_truth[rid] = new_vals
        if not changed:
            break

    return rule_truth, _find_cycle_rule_ids(by_id)


def preview_rules(rules, snapshot_results):
    """Returns (out, cycle_ids) -- out is a list of dicts describing current
    truth value of every rule x ticker combo (WITHOUT touching
    alert_state.json), used by the Streamlit app to show 'what would fire
    right now'; cycle_ids is the set of rule ids trapped in a circular
    reference so the UI can warn."""
    rule_truth, cycle_ids = compute_rule_truth(rules, snapshot_results)
    by_ticker = {r["ticker"]: r for r in snapshot_results}
    out = []
    for rule in rules:
        if not rule.get("enabled", True) or not rule.get("conditions"):
            continue
        for ticker in _applicable_tickers(rule, snapshot_results):
            row = by_ticker.get(ticker)
            if not row:
                continue
            is_true = passes_filter_chain(row, rule["conditions"], rule_truth)
            out.append({
                "rule_id": rule["id"],
                "rule_name": rule.get("name", ""),
                "ticker": ticker,
                "conditions": rule["conditions"],
                "row": row,
                "is_true_now": is_true,
            })
    return out, cycle_ids


def active_alerts_by_ticker(rules, snapshot_results, metric_labels=None):
    """{ticker: text} describing every enabled rule that is TRUE right now for
    that ticker, rendered with the live values that make it true.

    Feeds the Expert Take prompt's "ACTIVE ALERT RULES TRIGGERED" section,
    which was a dead parameter for the life of that feature: no caller ever
    passed one, so every analysis was told "None" whether or not rules had
    fired -- a positive claim that nothing triggered, not a missing section.

    Reuses preview_rules (the same evaluation behind the dashboard's Alerts
    column) and filters.describe_chain_with_values (the same rendering the
    AI-review payload uses), so the model is shown exactly what the user sees.

    Indexed once per call rather than evaluated per ticker: preview_rules walks
    every rule x ticker combination, so calling it inside a ~110-ticker refresh
    loop would be quadratic for no gain.
    """
    metric_labels = metric_labels or {}
    rule_by_id = {r["id"]: r for r in rules}
    out = {}
    for p in preview_rules(rules, snapshot_results)[0]:
        if not p["is_true_now"]:
            continue
        name = p["rule_name"] or "(unnamed rule)"
        detail = describe_chain_with_values(p["row"], p["conditions"], metric_labels, rule_by_id)
        out.setdefault(p["ticker"], []).append(f"- {name}: {detail}")
    return {t: "\n".join(lines) for t, lines in out.items()}


# Metrics that carry a previous Expert Take verdict: the verdict itself and its
# news-backed marker. A rule on either must not reach the Expert Take prompt, or
# the model is shown its own last answer. `flag` was on this list while it was
# an auto-vote that counted the verdict; since 2026-10-02 it is set only by
# hand, so a rule on it is the user's own judgement and may go in. (The
# automatic read is Expert Take itself, which since 2026-10-04 the columns
# decide in code.)
PRIOR_VERDICT_METRICS = {"expert_take", "expert_action", "expert_news_backed"}


def rules_using_prior_verdict(all_rules):
    """ids of rules that read a PRIOR_VERDICT_METRICS metric, directly or through
    a rule they reference, at any depth. Taken over ALL rules, disabled ones
    included, since an enabled rule can reference a disabled one."""
    by_id = {r.get("id"): r for r in all_rules}
    tainted = {
        rid for rid, r in by_id.items()
        if any(c.get("metric_a") in PRIOR_VERDICT_METRICS or c.get("metric_b") in PRIOR_VERDICT_METRICS
               for c in flatten_conditions(r.get("conditions", [])))
    }
    changed = True
    while changed:
        changed = False
        for rid, r in by_id.items():
            if rid not in tainted and _rule_references(r) & tainted:
                tainted.add(rid)
                changed = True
    return tainted


def active_alerts_for_prompt(snapshot_results, metric_labels=None):
    """active_alerts_by_ticker over the configured rules, minus any that read a
    prior Expert Take verdict (rules_using_prior_verdict), or None when no such
    rule is left -- the distinction build_expert_prompt renders as
    "not evaluated" rather than "evaluated, nothing fired".

    metric_labels is resolved from settings when not supplied; the import is
    local because stock_data is the heavier module and nothing else in this
    file needs it.
    """
    all_rules = load_rules()
    excluded = rules_using_prior_verdict(all_rules)
    rules = [r for r in all_rules
             if r.get("enabled", True) and r.get("conditions") and r.get("id") not in excluded]
    if not rules:
        return None
    if metric_labels is None:
        from stock_data import get_filterable_metrics, load_settings
        metric_labels = {v: k for k, v in get_filterable_metrics(load_settings()).items()}
    return active_alerts_by_ticker(rules, snapshot_results, metric_labels)


def alerts_text_for(alerts_by_ticker, ticker):
    """The per-ticker value build_expert_prompt expects: None when alerts were
    not evaluated at all (no rules configured, or the caller didn't ask), and
    "" when they were evaluated and nothing is currently true for this ticker.
    The two mean different things to the model, so don't collapse them."""
    if alerts_by_ticker is None:
        return None
    return alerts_by_ticker.get(ticker, "")


def evaluate_and_fire(all_rules, snapshot_results, state, metric_labels=None, due_rules=None,
                      message_rules=None):
    """Evaluation used by the scheduled alert_check.py run.
    Returns (messages list, updated_state dict). A list passed as `message_rules`
    gets one rule id per message, in order, so the caller can tell which rule a
    message that failed to send belonged to. `all_rules` is the COMPLETE
    ruleset -- needed so rule->rule references resolve even when the
    referenced rule isn't due today. `due_rules` (default: all_rules) is the
    subset that actually fires. `messages` is one Discord-ready table PER RULE
    that has at least one ticker to report.

    WHICH tickers a rule reports is its notify_mode (see NOTIFY_MODES):

      "incremental" (default) -- only tickers that newly went true this run
        (false -> true). A ticker that was already active stays silent, and a
        rule with no new tickers sends nothing at all.
      "full" -- every ticker matching right now, whether or not it is new. The
        rule therefore pings on every due run while anything matches, which is
        what makes it a daily status report rather than a change feed.

    Both modes keep alert_state.json equally up to date. A full rule does not
    READ the state to decide what to send, but it still writes it, so flipping
    a rule back to incremental doesn't re-announce everything that was already
    active."""
    if due_rules is None:
        due_rules = all_rules
    metric_labels = metric_labels or {}
    rule_truth, cycle_ids = compute_rule_truth(all_rules, snapshot_results)
    by_ticker = {r["ticker"]: r for r in snapshot_results}
    # ET, not the runner's local date. GitHub runners are UTC, and this job runs
    # at 21:00 ET -- 01:00-02:00 UTC the NEXT day -- so date.today() stamped
    # tomorrow. Only last_triggered_date is affected (edge-triggering runs off
    # was_active, not this field), so nothing was suppressed; the stamp was
    # simply a day ahead. ET is the timezone every other schedule decision here
    # uses (is_rule_due, the slot gate), so this makes the record agree with them.
    today = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    new_state = dict(state)
    reported_by_rule = {}  # rule_id -> [ticker, ...] this run will announce

    for rule in due_rules:
        if not rule.get("enabled", True) or not rule.get("conditions"):
            continue
        send_all = notify_mode(rule) == "full"
        for ticker in _applicable_tickers(rule, snapshot_results):
            row = by_ticker.get(ticker)
            if not row:
                continue
            is_true = passes_filter_chain(row, rule["conditions"], rule_truth)
            key = f"{rule['id']}:{ticker}"
            prev = new_state.get(key, {"was_active": False, "last_triggered_date": None})

            newly_true = is_true and not prev.get("was_active")
            reporting = is_true and (send_all or newly_true)
            if reporting:
                reported_by_rule.setdefault(rule["id"], []).append(ticker)
            # last_triggered_date tracks when this pair was last ANNOUNCED, so a
            # full rule stamps it every run it reports, an incremental one only
            # on the edge. was_active is the edge state and is written the same
            # way in both modes -- see the docstring.
            new_state[key] = {
                "was_active": is_true,
                "last_triggered_date": today if reporting else prev.get("last_triggered_date"),
            }

    if cycle_ids:
        print(f"WARNING: circular alert references detected among rule(s): {sorted(cycle_ids)} -- those rule references are treated as not matching.")

    rules_by_id = {r["id"]: r for r in all_rules}
    messages = []
    for rule_id, tickers in reported_by_rule.items():
        rule = rules_by_id.get(rule_id)
        if rule:
            built = build_discord_messages_for_rule(rule, tickers, by_ticker, metric_labels)
            messages.extend(built)
            if message_rules is not None:
                message_rules.extend([rule_id] * len(built))

    return messages, new_state


def _metrics_used_in_conditions(conditions):
    """Every metric referenced by a rule's condition chain, in first-seen
    order (metric_a always; metric_b too when compare_type is "metric"),
    deduplicated -- these become the table's columns."""
    seen = []
    for cond in flatten_conditions(conditions):
        for m in leaf_metrics(cond):
            if m and m not in seen:
                seen.append(m)
    return seen


# Labels for row fields a rule can read that are not filterable metrics: Wrap Scans is display-only, but a
# {"type": "wrap_scan"} item reads it (filters.leaf_metrics), so it becomes a column of the rule's Discord table.
_EXTRA_LABELS = {"wrap_scans": "Wrap Scans"}


def _format_cell(metric_key, value):
    if value is None:
        return "—"
    if metric_key == "tech_uptrend":
        return "Yes" if value else "No"
    # Before the int branch: bool IS an int, so Interested rendered as 1/0
    # while the rule builder and the table both say Yes/No.
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, float):
        return f"{value:,.1f}"
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, list):
        # A list field (Wrap Scans, read by a {"type": "wrap_scan"} item): its names, not Python's list repr.
        return ", ".join(str(v) for v in value) or "none"
    return str(value)


# Discord counts a message's length in UTF-16 code units, not Python code
# points, so every astral-plane character (emoji -- and the digests are full of
# them: the news header's 📰, the wrap-up's 📅/🔥, plus whatever the LLM emits)
# costs 2 on their side and 1 to len(). The 1900 limit against a 2000 cap
# absorbed that by luck; LLM-generated text is exactly where the luck would run
# out. Measure the way the receiver does instead.
def _discord_len(text):
    return len(text.encode("utf-16-le")) // 2


def hard_split_text(text, limit):
    """Splits `text` into pieces that each fit `limit` UTF-16 units, preferring
    whitespace boundaries and falling back to a mid-word cut.

    Exists because every chunker here guards with `... > limit and current`,
    which silently lets a FIRST item that alone exceeds the limit fall through
    and get POSTed -- earning a 400 from Discord and a dropped message that
    reads exactly like truncation. Nothing may be emitted without passing
    through this."""
    if _discord_len(text) <= limit:
        return [text]
    pieces, current = [], ""
    for word in text.split(" "):
        candidate = f"{current} {word}" if current else word
        if _discord_len(candidate) <= limit:
            current = candidate
            continue
        if current:
            pieces.append(current)
            current = ""
        # A single word longer than the limit (a URL, a base64 blob) still has
        # to go somewhere -- cut it mid-word rather than emit it oversized.
        while _discord_len(word) > limit:
            cut = limit
            while cut > 0 and _discord_len(word[:cut]) > limit:
                cut -= 1
            # cut == 0 means even ONE character is over the limit -- an astral
            # character costs 2 UTF-16 units, so any emoji against limit=1 does
            # it. Slicing [:0] appends "" and leaves `word` untouched, so the
            # outer loop spins forever; the nightly job hangs until the job
            # timeout kills it. limit=1 is reachable: both callers clamp with
            # max(..., 1) when the title/prefix eats the whole budget. Emit one
            # oversized character instead -- Discord may reject that single
            # message, which is recoverable; a hang is not.
            cut = max(cut, 1)
            pieces.append(word[:cut])
            word = word[cut:]
        current = word
    if current:
        pieces.append(current)
    return pieces


# Discord renders *, _, ~, ` and | as formatting. Rule names are user-typed and
# get interpolated straight into **bold** (and sit immediately above a ``` code
# fence), so an unbalanced * italicises the rest of the message and a backtick
# run can break out of the fence entirely.
_MARKDOWN_SPECIALS = ("\\", "*", "_", "~", "`", "|", ">")


def escape_markdown(text):
    out = str(text)
    for ch in _MARKDOWN_SPECIALS:
        out = out.replace(ch, "\\" + ch)
    return out


def _ascii_table(headers, rows):
    widths = [len(str(h)) for h in headers]
    for r in rows:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(str(c)))

    def fmt_row(cells):
        return " | ".join(str(c).ljust(widths[i]) for i, c in enumerate(cells))

    sep = "-+-".join("-" * w for w in widths)
    return "\n".join([fmt_row(headers), sep] + [fmt_row(r) for r in rows])


def chunked_table_messages(title, headers, all_rows, limit=1900):
    """One monospace table under `title`, split across as many Discord
    messages as it takes to stay under `limit` chars. Every chunk repeats the
    title (suffixed "(part N)") and the header row, so each one is readable
    standalone. Returns [] for no rows."""
    if not all_rows:
        return []

    def build_chunk(rows_subset, part=None):
        table = _ascii_table(headers, rows_subset)
        head = title + (f" (part {part})" if part else "")
        return f"{head}\n```\n{table}\n```"

    whole = build_chunk(all_rows)
    if _discord_len(whole) <= limit:
        return [whole]

    # Doesn't fit in one message -- split rows across multiple, each with
    # its own header/title so every chunk is readable standalone.
    messages, current, part = [], [], 1
    for r in all_rows:
        trial = current + [r]
        if _discord_len(build_chunk(trial, part)) > limit and current:
            messages.append(build_chunk(current, part))
            part += 1
            current = [r]
        else:
            current = trial
        # A single row that doesn't fit even on its own used to ride the
        # `and current` guard above straight out to Discord and 400. Cut it
        # up instead. Reachable via a very wide rule (many metric columns) or
        # a long user-typed rule name in the title.
        if len(current) == 1 and _discord_len(build_chunk(current, part)) > limit:
            head = title + f" (part {part})"
            overhead = _discord_len(f"{head}\n```\n\n```")
            for piece in hard_split_text(_ascii_table(headers, current), max(limit - overhead, 1)):
                messages.append(f"{head}\n```\n{piece}\n```")
                part += 1
                head = title + f" (part {part})"
            current = []
    if current:
        messages.append(build_chunk(current, part))
    return messages


def chunked_line_messages(text, limit=1900, head_for_part=None):
    """Splits a newline-separated blob across Discord messages on line
    boundaries, hard-splitting any single line that doesn't fit on its own.

    `head_for_part(part_index)` optionally supplies a prefix line per message
    (part_index is 0-based), so a multi-part digest can repeat its title. The
    prefix counts toward `limit`.

    Shared by the weekly wrap-up header and the news digest, both of which
    previously either had no length check at all or let an oversized single
    line through."""
    def head(part):
        return head_for_part(part) if head_for_part else None

    def wrap(body, part):
        h = head(part)
        return f"{h}\n{body}" if h else body

    lines = [ln for ln in text.split("\n") if ln.strip() or text.strip() == ""]
    if not lines:
        return []

    messages, current, part = [], "", 0
    for ln in lines:
        # A line that can't fit even alone gets cut up rather than emitted
        # oversized (the `and current` bug this replaces).
        room = limit - _discord_len(wrap("", part))
        for piece in hard_split_text(ln, max(room, 1)):
            candidate = f"{current}\n{piece}" if current else piece
            if _discord_len(wrap(candidate, part)) > limit and current:
                messages.append(wrap(current, part))
                part += 1
                current = piece
            else:
                current = candidate
    if current:
        messages.append(wrap(current, part))
    return messages


def build_discord_messages_for_rule(rule, tickers, snapshot_by_ticker, metric_labels, limit=1900):
    """Builds one or more Discord-ready messages for a single rule: a
    monospace table with Ticker as the first column, then a Watchlist column
    for ALL-scope rules (so recipients see which market each ticker belongs
    to at a glance), then one column per metric referenced in the rule's
    conditions with that ticker's current value. Splits into multiple messages
    (repeating the header) if the full table would exceed Discord's ~2000-char
    limit. Returns [] if `tickers` is empty."""
    if not tickers:
        return []

    # For ALL-scope rules, inject a Watchlist column so it's clear which
    # market each ticker belongs to (especially when US and India tickers
    # share similar names or are both in the same fired-rule batch).
    include_watchlist_col = rule.get("scope") == "ALL"
    if include_watchlist_col:
        from stock_data import load_markets_registry
        registry = load_markets_registry()

    metrics = _metrics_used_in_conditions(rule.get("conditions", []))
    headers = ["Ticker"] + (["Watchlist"] if include_watchlist_col else []) + [metric_labels.get(m) or _EXTRA_LABELS.get(m, m) for m in metrics]
    all_rows = []
    for t in tickers:
        row = snapshot_by_ticker.get(t, {})
        if include_watchlist_col:
            mkey = row.get("market", "")
            wl_label = registry.get(mkey, {}).get("label", mkey)
            all_rows.append([t, wl_label] + [_format_cell(m, row.get(m)) for m in metrics])
        else:
            all_rows.append([t] + [_format_cell(m, row.get(m)) for m in metrics])

    name = rule.get("name") or "(unnamed)"
    scope_label = _scope_label(rule.get("scope"))
    title = f"**{escape_markdown(name)}** — {scope_label}"
    return chunked_table_messages(title, headers, all_rows, limit=limit)


# Discord webhooks throttle bursts (roughly 5 requests per 2 seconds). A
# batch of many messages -- the weekly wrap-up alone can produce 15-25 --
# sent back-to-back trips this well before running out of messages, and a
# 429'd message used to just be dropped: the digest would visibly stop
# partway through on the Discord side, reading exactly like truncation even
# though every message was well under Discord's size limit. Retrying on 429
# using Discord's own `retry_after` (seconds) fixes that at the root.
DISCORD_MAX_RATE_LIMIT_RETRIES = 3
DISCORD_DEFAULT_RETRY_WAIT = 1.0

# A 5xx from Discord or a connection that never opened is retried too
# (2026-11-22): one 502 used to drop that message, and for the weekly wrap-up
# (fail-fast) the whole week's post. Both mean Discord did not take the message,
# so a repost almost never duplicates it (a connection Discord drops after
# reading the request is the one rare exception). A READ timeout is NOT retried: the request
# reached Discord and the message may well have been posted, so a retry could
# post it twice -- it fails the message as before.
DISCORD_SERVER_ERROR_STATUSES = (500, 502, 503, 504)
DISCORD_SERVER_ERROR_RETRIES = 2
DISCORD_SERVER_ERROR_WAITS = (2.0, 5.0)


def _server_error_wait(attempt):
    return DISCORD_SERVER_ERROR_WAITS[min(attempt, len(DISCORD_SERVER_ERROR_WAITS) - 1)]


def _post_discord(webhook_url, content):
    """Posts one message to `webhook_url`, retrying on a 429 rate-limit
    response (see module note above), and on a 5xx or a connection error
    (DISCORD_SERVER_ERROR_RETRIES times, with a growing wait; never on a read
    timeout). Returns (ok, detail) -- detail is '' on success, otherwise a
    short human-readable reason (the HTTP status + response body, or the
    network exception text) once retries (if any) are exhausted."""
    attempt = 0
    server_attempt = 0
    while True:
        try:
            resp = requests.post(webhook_url, json={"content": content}, timeout=10)
        except requests.ConnectionError as e:
            # ConnectTimeout is a ConnectionError too (never sent); ReadTimeout is
            # not one, and falls to the next clause.
            if server_attempt < DISCORD_SERVER_ERROR_RETRIES:
                time.sleep(_server_error_wait(server_attempt))
                server_attempt += 1
                continue
            return False, str(e)
        except requests.RequestException as e:
            return False, str(e)
        if resp.status_code in (200, 204):
            return True, ""
        if resp.status_code in DISCORD_SERVER_ERROR_STATUSES and server_attempt < DISCORD_SERVER_ERROR_RETRIES:
            time.sleep(_server_error_wait(server_attempt))
            server_attempt += 1
            continue
        if resp.status_code == 429 and attempt < DISCORD_MAX_RATE_LIMIT_RETRIES:
            wait = DISCORD_DEFAULT_RETRY_WAIT
            try:
                wait = float(resp.json().get("retry_after", wait))
            except Exception:
                pass
            time.sleep(wait)
            attempt += 1
            continue
        return False, f"{resp.status_code}: {resp.text[:200]}"


# There used to be a send_discord(webhook, content) -> bool wrapper here for
# the headless callers. It was removed once alert_check.py and news_check.py
# moved to send_discord_batch: both were looping it with no delay at all, which
# meant a burst (a cold-start alert run is ~17 messages) leaned entirely on
# _post_discord's 3 rate-limit retries, and exhausting them dropped a message
# in the middle of a digest. The batch below paces its posts instead. Use it
# for a single message too -- send_discord_batch(url, [msg]).

DISCORD_BATCH_PACING_SECONDS = 0.3

# Shown in the app's sidebar and appended to every Discord batch (as small
# "-#" subtext). The app's AI verdicts come with entry and stop levels, and
# Discord posts get forwarded out of context.
DISCLAIMER = "For personal research only — not investment advice. AI-written text can be wrong; check before acting."
DISCORD_FOOTER = f"-# {DISCLAIMER}"
# Discord rejects a message over 2000 characters; the message builders stay
# under 1900, which this footer must not push past.
_DISCORD_SAFE_LEN = 1900


def with_disclaimer(messages):
    """`messages` with DISCORD_FOOTER on the end: added to the last message
    when it fits under _DISCORD_SAFE_LEN, otherwise sent as one more short
    message. An empty batch stays empty -- no message for a footer alone."""
    messages = list(messages)
    if not messages:
        return messages
    # _discord_len, like every other length check here: len() counts an emoji
    # once, Discord counts it twice.
    if _discord_len(messages[-1]) + 1 + _discord_len(DISCORD_FOOTER) <= _DISCORD_SAFE_LEN:
        messages[-1] = f"{messages[-1]}\n{DISCORD_FOOTER}"
    else:
        messages.append(DISCORD_FOOTER)
    return messages


def send_discord_batch(webhook_url, messages, stop_on_failure=True, failed=None):
    """Posts each of `messages` in order via _post_discord, pacing them
    slightly (see DISCORD_BATCH_PACING_SECONDS) so a multi-message batch
    -- the weekly wrap-up especially -- mostly avoids Discord's rate limit
    in the first place, rather than relying solely on _post_discord's
    retry-on-429. Stops at the first (non-retryable) failure. Returns
    (ok, detail) -- detail is '' on full success, otherwise the specific
    reason the failing message was rejected. Used by the interactive
    Streamlit buttons and the weekly wrap-up's automated send (unlike
    send_discord, which only returns a bool) so the caller can show/log the
    real cause instead of a generic 'check the webhook URL' message that's
    equally true whether the webhook is dead or a specific message got
    rejected.

    `stop_on_failure=False` posts the remaining messages anyway and reports the
    first failure at the end -- what a multi-part digest wants, since one
    rejected part shouldn't swallow the other four. The default stays True so
    the wrap-up and the interactive buttons keep their existing fail-fast
    behavior.

    Every batch ends with the DISCLAIMER footer (with_disclaimer) -- all
    Discord output (alerts, wrap-up, news digest, the app's buttons) comes
    through here, so this is the one place it is added.

    A list passed as `failed` gets the index (into `messages`) of every message
    that did not reach Discord -- with stop_on_failure, the failing one and every
    one after it. The footer sent as a message of its own is not one of
    `messages` and is never listed."""
    first_detail = ""
    count = len(messages)
    for idx, content in enumerate(with_disclaimer(messages)):
        if idx > 0:
            time.sleep(DISCORD_BATCH_PACING_SECONDS)
        ok, detail = _post_discord(webhook_url, content)
        if not ok:
            if stop_on_failure:
                if failed is not None:
                    failed.extend(range(idx, count))
                return False, detail
            if failed is not None and idx < count:
                failed.append(idx)
            first_detail = first_detail or detail
    return (not first_detail), first_detail
