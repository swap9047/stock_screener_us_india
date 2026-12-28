"""
Condition-based filtering, shared structure used by both:
  - the per-market custom filter builder on the watchlist tabs (conditions
    here narrow which tickers are SHOWN in the table)
  - the alert rule builder on the Alert Rules tab (conditions here determine
    when a Discord alert FIRES -- see alerts.py, which reuses
    passes_filter_chain from this module so filters and alerts always behave
    identically)

A single condition compares one metric to either another metric or a fixed
value:
    {"metric_a": "ema10", "operator": ">", "compare_type": "value", "value": 40}
    {"metric_a": "ema20", "operator": ">", "compare_type": "metric", "metric_b": "ema40"}

When compare_type is "metric", metric_b may optionally be scaled with a
multiplier and/or offset before the comparison -- e.g. "Vol 10D Avg >= 1.4 *
Vol 100D Avg" is:
    {"metric_a": "avg_volume_10d", "operator": ">=", "compare_type": "metric",
     "metric_b": "avg_volume_100d", "multiplier": 1.4, "offset": 0}
The effective right-hand side is always: row[metric_b] * multiplier + offset
(multiplier defaults to 1, offset defaults to 0, so old saved conditions
without these keys behave exactly as before).

Multiple conditions chain left-to-right, each with its own "logic" field
("AND" or "OR", default "AND") describing how it combines with the running
result of everything before it. The first condition's "logic" is ignored
(nothing precedes it). This allows mixed chains like:
    cond1 AND cond2 AND cond3 OR cond4
evaluated strictly left to right (no parentheses/precedence -- matches how
most simple rule builders, e.g. Zapier/IFTTT, work).

Custom filters are stored per market in custom_filters.json:
{"US": [ {...condition, "id": "..."}, ... ], "INDIA": [ ... ]}

Fixed ("value") comparisons accept text as well as numbers -- e.g.
{"metric_a": "tech_uptrend", "operator": "==", "compare_type": "value",
 "value": "Yes"} matches the same rows as {"value": 1}. Numeric-looking text
("45", "1.4", "1,000,000", "5%", "10L", "2Cr") is parsed to a number;
"yes"/"true"/"no"/"false" (any case) map to 1/0 when the metric itself is
numeric (so it lines up with 0/1 fields like Tech Uptrend); a numeric metric
against any other text fails the condition; a text metric compares as a
case-insensitive string.
See _coerce_fixed_value below.
"""

import operator as op
import os
import re

from stage_analysis import CATEGORICAL_FIELDS as STAGE_CATEGORICAL_METRICS
from stage_analysis import TEXT_FIELDS as STAGE_TEXT_FIELDS
from stage_analysis import stage_code
from ticker_notes import FLAG_CHOICES

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CUSTOM_FILTERS_FILE = os.path.join(SCRIPT_DIR, "custom_filters.json")

OPERATORS = {
    ">": op.gt,
    "<": op.lt,
    ">=": op.ge,
    "<=": op.le,
    "==": None,  # handled with tolerance below
}

# "in" is implemented inline in passes_filter (it needs the candidate list, not
# a two-argument operator), so it is NOT a key in OPERATORS -- hence this set for
# "is this operator one we implement?". Leaving it out silently rejected every
# categorical condition (flag in [Green], trend in [Uptrend, ...]).
VALID_OPERATORS = set(OPERATORS) | {"in"}

# How a {"type": "wrap_scan"} item is named in a description and in the Filters panel's menu: "Wrap scan: <name>".
WRAP_SCAN_PREFIX = "Wrap scan: "

# "==" is approx-equal: most metrics (RSI, RS, returns, ratios) are stored to 1 decimal. Price levels are stored
# to 2+ decimals since 2026-11-22 (stock_data.round_price), so on a low-priced stock this tolerance is coarse --
# "==" on a price level is rarely what a rule means; prefer < / > or the below/crossed flags.
EQ_TOLERANCE = 0.05

# Metric field -> its full set of valid values, for any metric that's really
# a category/label rather than a continuous number (Trend, Vol Trend, VStop
# Dir, Tech Uptrend). The app's condition builders use this to swap the
# free-text "Value" box for a multiselect of the real values, and to enable
# the "in" operator (match ANY of several selected values, e.g. Trend in
# [Downtrend, Strong Downtrend]) instead of only single-value "==".
CATEGORICAL_METRICS = {
    # "Mixed" = the four trend conditions disagree (stock_data.compute_trend).
    "trend": ["Strong Uptrend", "Uptrend", "Mixed", "Downtrend", "Strong Downtrend"],
    "volume_trend": ["Exploding", "In-line", "Declining"],
    "vstop_weekly_direction": ["Up", "Down"],
    "tech_uptrend": ["Yes", "No"],
    # Flowchart outcomes -- stock_data.TA_RULES_OUTCOMES, same order.
    "ta_rules": ["Bullish Signal", "Maintain/Add", "Wait/Watch",
                 "Momentum Fading", "Be Cautious", "Exit"],
    "flag": FLAG_CHOICES,  # see ticker_notes.py -- Red/Yellow/Green/Blue
    "expert_take": ["Accumulate", "Hold", "Caution", "Pending"],
    # The verdict with what to do (expert_views.EXPERT_ACTIONS, best-first; owner, 2026-12-28).
    "expert_action": ["Accumulate · Add", "Accumulate · Wait for retracement", "Accumulate · Wait for strength",
                      "Hold · Wait for breakout", "Hold · Don't add", "Caution", "Pending"],
    # conviction.CONVICTION_VALUES, best-first (2026-11-29).
    "conviction": ["High", "Medium", "Low"],
    # Did the Expert Take verdict have any news behind it, or is it a
    # technicals-only read? Best-first like every categorical here.
    "expert_news_backed": ["Yes", "No"],
    # Boolean, offered as Yes/No exactly like tech_uptrend above. No engine
    # change needed: _coerce_fixed_value already maps yes/no words onto a
    # bool `a`.
    "interested": ["Yes", "No"],
    # The full vocabulary fundamentals_eval._validate_sentiment can return --
    # "Unknown" included, since that's what a stale//evidence-less view
    # resolves to and you may well want to filter for exactly those.
    "sentiment": ["Positive", "Neutral", "Negative", "Unknown"],
    # Net Vol 10D: accumulation vs distribution (stock_data sets exactly these
    # two, or None). It was a plain text metric, so it got a free-text box
    # instead of a dropdown and sorted alphabetically -- Negative first.
    "net_volume_10d_dir": ["Positive", "Negative"],
    # Stage Analysis, uploaded from the indicator's CSV export
    # (stage_analysis.py): Stage / Stage Mom / CE / PEAD / Stage Vol and the TheWrap words.
    # Declared best-first there. Stage Periods is a count, so it is not here.
    **STAGE_CATEGORICAL_METRICS,
}


# Old metric key -> current key, for keys that have been renamed. Applied when
# rules, custom filters and snapshot rows are LOADED (migrate_condition_keys,
# stock_data.load_data_snapshot), not only by migrating the JSON once: a stale
# copy of alerts_config.json -- a container's local file pushed back with "Push
# to GitHub", say -- would otherwise re-introduce an old key, and a condition on
# a key no row carries silently never matches.
#
# The rel_ret_* trio were named for the Nifty 500 ("n500", and "n50" for the
# 1-week one) and labelled "vs Nifty 500", but each row is measured against its
# OWN index benchmark -- SPY for US listings -- so "1M Ret vs Nifty 500 > 5" on a
# US ticker was really a test against the S&P 500.
METRIC_RENAMES = {
    "rel_ret_1w_n50": "rel_ret_1w_index",
    "rel_ret_1m_n500": "rel_ret_1m_index",
    "rel_ret_6m_n500": "rel_ret_6m_index",
}


# Old -> current VALUE of a categorical metric, applied to snapshot rows as
# they are loaded (stock_data.load_data_snapshot). A refresh recomputes every
# row it fetches, but a row reject_stale_rows HOLDS (Yahoo served an older one)
# keeps its stored value, so without this the old label would linger on it
# until Yahoo caught up.
VALUE_RENAMES = {
    "ta_rules": {"Maintain Position / Add": "Maintain/Add"},
}


def migrate_condition_keys(conditions):
    """Rewrite renamed metric keys (METRIC_RENAMES) in a condition list, in
    place. Returns the same list."""
    for cond in flatten_conditions(conditions):
        for field in ("metric_a", "metric_b"):
            if cond.get(field) in METRIC_RENAMES:
                cond[field] = METRIC_RENAMES[cond[field]]
    return conditions


def flatten_conditions(conditions):
    """Every LEAF item of a chain -- a metric comparison, a {"type": "rule"} reference or a {"type": "stage"}
    item -- descending into {"type": "any"} groups (owner, 2026-12-04). The same objects, not copies, so a caller
    may edit them in place. Non-dict members are skipped: the files are hand-editable and nothing above the
    engine has a try."""
    out = []
    for cond in conditions if isinstance(conditions, list) else []:
        if not isinstance(cond, dict):
            continue
        if cond.get("type") == "any":
            out.extend(flatten_conditions(cond.get("conditions")))
        else:
            out.append(cond)
    return out


def leaf_metrics(cond):
    """The metric keys one LEAF item reads: metric_a (and metric_b for a metric comparison), "stage" for a Stage
    item, none for a rule reference. Callers that list a rule's columns or audit its metrics use this over
    flatten_conditions, so a group's inner metrics are never missed."""
    if cond.get("type") == "stage":
        return ["stage"]
    if cond.get("type") == "wrap_scan":
        return ["wrap_scans"]
    if cond.get("type") == "rule":
        return []
    out = [cond.get("metric_a")]
    if cond.get("compare_type") == "metric":
        out.append(cond.get("metric_b"))
    return out


# Metrics whose row value is TEXT, so they can't be a scaled Metric B (see
# _resolve_metric_b). Categoricals are text except the two that are stored as
# numbers/booleans (tech_uptrend 0/1, interested True/False), plus the free-text
# and label fields. A text metric missing from here is only a UX gap -- the
# builder offers it and the condition quietly never matches -- not a crash.
TEXT_METRICS = (
    {k for k in CATEGORICAL_METRICS if k not in ("tech_uptrend", "interested")}
    | {"net_volume_10d_dir", "note", "thesis", "index_name", "company_name", "data_end", "reported_qtr"}
    | set(STAGE_TEXT_FIELDS)
)


def _normalize_conditions(val):
    """Accepts old formats -- a plain list with no per-item "logic" (implicit
    AND), or the short-lived {"logic": "AND"/"OR", "filters": [...]}
    global-logic format -- and always returns a flat list of conditions,
    each carrying its own "logic" key."""
    if isinstance(val, dict):
        global_logic = val.get("logic", "AND")
        items = val.get("filters", [])
    else:
        global_logic = "AND"
        items = val or []
    out = []
    for item in items:
        item = dict(item)
        item.setdefault("logic", global_logic)
        out.append(item)
    return migrate_condition_keys(out)


def load_custom_filters():
    """Returns {market_key: [condition, ...]} for every registered market
    (see stock_data.load_markets_registry()), plus any additional keys
    already present in the raw JSON -- defensive union, not a hardcoded
    "US"/"INDIA" whitelist, so a newly added market's filters are never
    silently dropped."""
    from stock_data import load_markets_registry
    registry_keys = set(load_markets_registry().keys())
    from stock_data import read_json_strict
    if not os.path.exists(CUSTOM_FILTERS_FILE):
        return {k: [] for k in registry_keys}
    data = read_json_strict(CUSTOM_FILTERS_FILE, {}) or {}
    all_keys = registry_keys | set(data.keys())
    return {k: _normalize_conditions(data.get(k, [])) for k in all_keys}


def save_custom_filters(all_filters):
    from stock_data import atomic_write_json
    atomic_write_json(CUSTOM_FILTERS_FILE, all_filters)


def get_market_filters(market):
    return load_custom_filters().get(market, [])


def save_market_filters(market, filter_list):
    all_filters = load_custom_filters()
    all_filters[market] = filter_list
    save_custom_filters(all_filters)


_BOOL_TRUE_WORDS = {"yes", "true", "1"}
_BOOL_FALSE_WORDS = {"no", "false", "0"}

# Units a typed threshold may carry (2026-11-22). Indian lakh / crore as well as
# K / M / B, since both kinds of watchlist are screened here.
_NUMBER_UNITS = {
    "k": 1e3, "m": 1e6, "mn": 1e6, "b": 1e9, "bn": 1e9,
    "l": 1e5, "lac": 1e5, "lacs": 1e5, "lakh": 1e5, "lakhs": 1e5,
    "cr": 1e7, "crore": 1e7, "crores": 1e7,
}
_NUMBER_TEXT_RE = re.compile(
    r"^([+-]?)\s*[$₹]?\s*(\d[\d,]*(?:\.\d+)?|\.\d+)\s*(%|[a-z]+)?$", re.IGNORECASE)
# Thousands separators: Western 1,000,000 or Indian 10,00,000 grouping. Anything
# else ("1,2", "12,34") is not read as a number -- it may be a decimal comma.
_GROUPED_RE = re.compile(r"^(\d{1,3}(,\d{3})+|\d{1,2}(,\d{2})*,\d{3})$")


def parse_number_text(text):
    """A typed threshold as a float, or None when it is not a number.

    Plain numbers ("45", "-1.5", "1e6"), and also what people actually type:
    thousands separators ("1,000,000", "10,00,000"), a trailing % ("5%" -> 5.0:
    every % metric -- Perf 1M %, ROE %, % Chg -- is stored as the percent
    figure, 5.0 for 5%, not 0.05), and units K / M / B (1e3 / 1e6 / 1e9) and
    L / lakh (1e5) and Cr / crore (1e7), with or without a space ("10L",
    "1.5 Cr"). Until 2026-11-22 all of those stayed strings, and a numeric
    metric was then compared with them as TEXT, lexicographically: "Avg Vol >
    10L" matched by the first character, in the filters and in the Discord
    alerts alike."""
    if isinstance(text, bool):
        return None
    if isinstance(text, (int, float)):
        return float(text)
    if not isinstance(text, str):
        return None
    stripped = text.strip()
    if not stripped:
        return None
    try:
        return float(stripped)
    except ValueError:
        pass
    m = _NUMBER_TEXT_RE.match(stripped)
    if not m:
        return None
    sign, digits, unit = m.group(1), m.group(2), (m.group(3) or "").lower()
    if "," in digits:
        whole = digits.split(".")[0]
        if not _GROUPED_RE.match(whole):
            return None
        digits = digits.replace(",", "")
    if unit == "%" or not unit:
        factor = 1.0
    elif unit in _NUMBER_UNITS:
        factor = _NUMBER_UNITS[unit]
    else:
        return None
    value = float(digits) * factor
    return -value if sign == "-" else value


def _coerce_fixed_value(a, value):
    """Coerces a fixed ("value") comparison target to line up with `a`
    (the current metric_a value) at compare time:
      - non-string values (old saved filters, already numeric) pass through
      - numeric-looking text ("45", "1.4", "1,000,000", "5%", "10L", "2Cr")
        -> float (see parse_number_text)
      - "yes"/"true"/"no"/"false" (any case) -> 1/0, but only when `a` is
        itself numeric, so it matches 0/1 fields like Tech Uptrend
      - anything else is left as a stripped string for case-insensitive
        string comparison (e.g. a categorical metric)
    """
    if not isinstance(value, str):
        return value
    stripped = value.strip()
    number = parse_number_text(stripped)
    if number is not None:
        return number
    lowered = stripped.lower()
    if isinstance(a, (int, float, bool)):
        if lowered in _BOOL_TRUE_WORDS:
            return 1 if not isinstance(a, bool) else True
        if lowered in _BOOL_FALSE_WORDS:
            return 0 if not isinstance(a, bool) else False
    return stripped


def _resolve_metric_b(row, filt):
    """Returns the effective right-hand-side value for a condition, or None
    if it can't be resolved (missing metric). Applies multiplier/offset when
    compare_type is "metric" (both default to identity: *1 +0); for the
    "in" operator returns the raw list of selected values unchanged (each
    item gets coerced individually in passes_filter, since they need to be
    compared against `a` one at a time); otherwise coerces a single text
    fixed value (see _coerce_fixed_value)."""
    if filt.get("compare_type") == "metric":
        b = row.get(filt.get("metric_b"))
        if b is None:
            return None
        # A text metric on the right (Trend, Flag, Company Name, ...) can't be
        # scaled. This used to evaluate `b * multiplier + offset` regardless,
        # and "Uptrend" * 1 + 0 raised TypeError -- uncaught in passes_filter,
        # so one such condition took down every tab of the app AND the nightly
        # alert_check.py run. The builder no longer offers text metrics as
        # Metric B (see TEXT_METRICS), but a saved or hand-edited rule can still
        # carry one, so fail the condition closed here as well.
        if isinstance(b, bool):
            b = int(b)
        if not isinstance(b, (int, float)):
            return None
        # `is None`, not `or 1`: a multiplier of 0 is a real value, and `0 or 1`
        # silently turned "Vol 10D > 0 x Vol 100D" into "Vol 10D > Vol 100D".
        multiplier = filt.get("multiplier")
        multiplier = 1 if multiplier is None else multiplier
        offset = filt.get("offset") or 0
        # float(), failing closed: the builder's number_input only ever writes
        # numbers, but a hand-edited "1.5" or "abc" reached `b * multiplier`
        # and raised TypeError (or, for an int b, repeated the string) -- the
        # same uncaught path the TEXT metric guard above exists for.
        # Numbers pass through untouched, so an int metric with no scaling stays
        # an int and the alert preview keeps printing it without a ".0".
        try:
            multiplier, offset = (x if isinstance(x, (int, float)) else float(x)
                                  for x in (multiplier, offset))
        except (TypeError, ValueError):
            return None
        return b * multiplier + offset
    if filt.get("operator") == "in":
        return filt.get("value")
    if filt.get("compare_type") != "value" or "value" not in filt:
        # Neither a metric nor a fixed value: malformed. Guessing "value" here
        # would compare against whatever `value` happened to be (or KeyError).
        # No saved condition omits compare_type -- checked across all 60 in
        # alerts_config.json and custom_filters.json.
        return None
    value = filt["value"]
    if isinstance(value, (list, dict)):
        # A list only means something to "in" (handled above). With any other
        # operator it reached the comparison and `55.0 > ["Yes"]` raised
        # TypeError -- uncaught, so one hand-edited condition took down every
        # tab and the nightly job, the exact failure this function's docstring
        # promises cannot happen. The builder cannot produce this shape.
        return None
    return _coerce_fixed_value(row.get(filt.get("metric_a")), value)


def _get_metric_val(row, metric_key):
    # There used to be a per-row fallback here for a missing expert_take that
    # re-read expert_views.json for every row (inside compute_rule_truth's
    # fixed-point loop) and returned the raw verdict title-cased -- so a
    # failed-generation placeholder counted as "Hold" headless while the app
    # said "Pending". Every row source now carries the guarded value
    # (stock_data.apply_view_fields_to_rows), so a missing one is just missing.
    return row.get(metric_key)


def passes_filter(row, filt):
    """Returns True/False for a single condition against one row. A missing
    value (metric not computed for this ticker) fails the condition.

    A MALFORMED condition also fails rather than raising. The keys used to be
    read with [], so a condition missing metric_a/operator/compare_type, or
    carrying an operator this engine doesn't implement, raised KeyError -- and
    with no try/except anywhere above (passes_filter_chain, compute_rule_truth,
    evaluate_and_fire) that took down every tab of the app AND the nightly
    alert_check.py. The builders can't produce such a condition, but
    alerts_config.json / custom_filters.json are hand-editable and pushed
    between machines. Failing closed matches the same choice made for a
    non-numeric Metric B in _resolve_metric_b.
    """
    metric_a = filt.get("metric_a")
    operator_symbol = filt.get("operator")
    if not isinstance(metric_a, str) or operator_symbol not in VALID_OPERATORS:
        return False
    a = _get_metric_val(row, metric_a)
    if a is None:
        return False
    b = _resolve_metric_b(row, filt)
    if b is None:
        return False

    if operator_symbol == "in":
        # Matches if `a` equals ANY of the selected values -- e.g. Trend in
        # [Downtrend, Strong Downtrend]. Used for categorical metrics (see
        # CATEGORICAL_METRICS), where `value` is a list of option strings
        # picked from a multiselect, not a single typed value.
        candidates = b if isinstance(b, list) else [b]
        coerced = [_coerce_fixed_value(a, v) for v in candidates]
        if isinstance(a, str):
            a_cmp = a.strip().lower()
            return a_cmp in {str(v).strip().lower() for v in coerced}
        return any(
            (a == v) or (isinstance(v, (int, float)) and not isinstance(v, bool) and abs(a - v) <= EQ_TOLERANCE)
            for v in coerced
        )

    if isinstance(b, str) and isinstance(a, (int, float)) and not isinstance(a, bool):
        # A number against text that is not a number (yes/no words were already
        # mapped onto 0/1 by _coerce_fixed_value): no meaningful answer, so the
        # condition fails closed. This used to compare str(a) with the text
        # lexicographically, so "Avg Vol > abc" or a mistyped threshold matched
        # an arbitrary set of rows, in the filters and in the Discord alerts.
        return False
    if isinstance(a, str) or isinstance(b, str):
        # Only equality is really meaningful for strings; other operators
        # fall back to lexicographic comparison rather than erroring (ISO dates
        # such as Data Thru compare correctly this way).
        a_cmp, b_cmp = str(a).strip().lower(), str(b).strip().lower()
        if operator_symbol == "==":
            return a_cmp == b_cmp
        return OPERATORS[operator_symbol](a_cmp, b_cmp)
    if operator_symbol == "==":
        return abs(a - b) <= EQ_TOLERANCE
    return OPERATORS[operator_symbol](a, b)


def _passes_rule_cond(row, cond, rule_truth):
    """Evaluates a rule-reference condition ({"type": "rule", "rule_id":
    "..."}) against one row: true iff the referenced rule is true for this
    ticker in the current snapshot. Without rule_truth context it can't be
    resolved, so it fails (False) rather than guessing. rule_truth has the
    shape {rule_id: {ticker: bool}} (see alerts.compute_rule_truth)."""
    if rule_truth is None:
        return False
    ticker = row.get("ticker", "")
    return bool(rule_truth.get(cond.get("rule_id"), {}).get(ticker, False))


def _passes_item(row, cond, rule_truth):
    """One chain item against one row. Besides a metric comparison and a rule reference, two composite items
    (owner, 2026-12-04): {"type": "any", "conditions": [...]} is true if ANY inner item is (so the Filters panel
    can write (A OR B) AND (C OR D), which a left-to-right chain cannot), and {"type": "stage", "values":
    ["S2"]} is true when the row's current Stage is one of those codes. The stored value is a label ("S2
    Advancing"), so a plain `stage in [...]` condition could say it too, but this item keeps to the code and does
    not depend on the label's wording; a blank or Unknown Stage never matches. A malformed item is False, never an exception:
    nothing above this has a try, and the nightly alert job runs it."""
    if not isinstance(cond, dict):
        return False
    kind = cond.get("type")
    if kind == "rule":
        return _passes_rule_cond(row, cond, rule_truth)
    if kind == "any":
        members = cond.get("conditions")
        if not isinstance(members, list):
            return False
        return any(_passes_item(row, m, rule_truth) for m in members)
    if kind == "stage":
        values = cond.get("values")
        code = stage_code(row.get("stage"))
        return isinstance(values, list) and code is not None and code in values
    if kind == "wrap_scan":
        return wrap_scan_matches(row, cond.get("name"), cond.get("matched", True))
    return passes_filter(row, cond)


def wrap_scan_matches(row, name, matched=True):
    """The {"type": "wrap_scan", "name": ..., "matched": true|false} item (owner, 2026-12-19): one of the owner's
    Wrap scans as a Yes / No filter. Yes = the row's Wrap Scans list names it (case and spacing ignored); No = the
    row was in an upload that carried the Wrap columns (its Wrap Match Count is set, 0 included) and the list does
    not. A row with no Wrap data fails both, like any missing value; so does a malformed item."""
    if not isinstance(name, str) or not name.strip() or not isinstance(matched, bool):
        return False
    if row.get("wrap_match_count") is None:
        return False
    want = " ".join(name.split()).lower()
    names = row.get("wrap_scans") or []
    hit = any(isinstance(n, str) and " ".join(n.split()).lower() == want for n in names)
    return hit == matched


def passes_filter_chain(row, conditions, rule_truth=None):
    """Evaluates a list of conditions left-to-right, combining each with the
    running result via its own "logic" field. Empty list => True (no
    restriction). Items may be metric comparisons (passes_filter), rule
    references ({"type": "rule", "rule_id": ...}), which resolve against
    `rule_truth` -- a {ticker: {rule_id: bool}} map computed once over the
    whole ruleset (see alerts.compute_rule_truth) -- or the composite "any" /
    "stage" items (see _passes_item)."""
    if not conditions:
        return True
    result = _passes_item(row, conditions[0], rule_truth)
    for cond in conditions[1:]:
        this_result = _passes_item(row, cond, rule_truth)
        if isinstance(cond, dict) and cond.get("logic", "AND") == "OR":
            result = result or this_result
        else:
            result = result and this_result
    return result


def apply_filters(rows, filter_list, rule_truth=None):
    """Returns the subset of rows that satisfy the full condition chain."""
    if not filter_list:
        return rows
    return [row for row in rows if passes_filter_chain(row, filter_list, rule_truth)]


def _metric_b_expr(filt, metric_labels):
    """Human-readable right-hand side, e.g. 'Vol 100D Avg', '1.4 * Vol 100D
    Avg', or '1.4 * Vol 100D Avg + 5' when a multiplier/offset is set. For
    "in", renders the selected values as a bracketed list, e.g.
    '[Downtrend, Strong Downtrend]'."""
    if filt.get("operator") == "in":
        values = filt.get("value") or []
        return "[" + ", ".join(str(v) for v in values) + "]"
    # .get() for the same reason passes_filter fails closed: a hand-edited
    # condition must not crash the description path either, which the UI and the
    # Discord message builder both call.
    if filt.get("compare_type") != "metric":
        return str(filt.get("value"))
    metric_b = filt.get("metric_b")
    label_b = metric_labels.get(metric_b, metric_b)
    multiplier = filt.get("multiplier")
    multiplier = 1 if multiplier is None else multiplier
    offset = filt.get("offset", 0) or 0
    expr = label_b
    if multiplier != 1:
        expr = f"{multiplier}× {expr}"
    if offset > 0:
        expr = f"{expr} + {offset}"
    elif offset < 0:
        expr = f"{expr} - {abs(offset)}"
    return expr


def describe_filter(filt, metric_labels, rule_by_id=None):
    """Human-readable form of one condition.

    Every key is read with .get(), for the same reason passes_filter fails
    closed: a hand-edited or cross-machine condition missing metric_a/operator
    used to raise KeyError here, and nothing above this has a try -- so the
    Alert Rules tab, the scan-filter captions, the weekly digest and the
    Discord message builder all died on a condition the ENGINE was already
    hardened to merely reject. A malformed condition now renders as the
    placeholder below and still evaluates to False."""
    if filt.get("type") == "rule":
        rule = (rule_by_id or {}).get(filt.get("rule_id"))
        name = (rule or {}).get("name") or filt.get("rule_id")
        return f'Alert "{name}" matches'
    if filt.get("type") == "any":
        members = filt.get("conditions")
        inner = [describe_filter(m, metric_labels, rule_by_id)
                 for m in (members if isinstance(members, list) else []) if isinstance(m, dict)]
        return "(" + " OR ".join(inner) + ")"
    if filt.get("type") == "stage":
        values = filt.get("values")
        return "Stage is " + " / ".join(str(v) for v in (values if isinstance(values, list) else []))
    if filt.get("type") == "wrap_scan":
        return f"{WRAP_SCAN_PREFIX}{filt.get('name') or '(no scan)'} is {'No' if filt.get('matched') is False else 'Yes'}"
    metric_a = filt.get("metric_a")
    label_a = metric_labels.get(metric_a, metric_a) if metric_a else "(no metric)"
    operator_symbol = filt.get("operator") or "(no operator)"
    return f"{label_a} {operator_symbol} {_metric_b_expr(filt, metric_labels)}"


def describe_chain(conditions, metric_labels, rule_by_id=None):
    """Human-readable description of a full condition chain, e.g.
    '10 WEMA > 40 WEMA AND RSI Daily > 45 OR RSI Weekly < 30'."""
    parts = []
    for i, cond in enumerate(conditions):
        prefix = "" if i == 0 else f" {cond.get('logic', 'AND')} "
        parts.append(f"{prefix}{describe_filter(cond, metric_labels, rule_by_id)}")
    return "".join(parts)


def _item_with_values(row, cond, metric_labels, rule_by_id):
    """One item of describe_chain_with_values: a group shows each inner item with its values, in parentheses."""
    if cond.get("type") in ("rule", "stage", "wrap_scan"):
        return describe_filter(cond, metric_labels, rule_by_id)
    if cond.get("type") == "any":
        members = cond.get("conditions")
        inner = [_item_with_values(row, m, metric_labels, rule_by_id)
                 for m in (members if isinstance(members, list) else []) if isinstance(m, dict)]
        return "(" + " OR ".join(inner) + ")"
    # .get(), same reason as describe_filter above -- this path is reached
    # from the alert preview and the AI-review payload, neither of which
    # has a try above it.
    metric_a = cond.get("metric_a")
    label_a = metric_labels.get(metric_a, metric_a) if metric_a else "(no metric)"
    val_a = _get_metric_val(row, metric_a) if metric_a else None
    val_a_str = f"{val_a:.1f}" if isinstance(val_a, float) else str(val_a)
    expr_b = _metric_b_expr(cond, metric_labels)
    if cond.get("operator") == "in":
        # expr_b is already the full bracketed value list -- no separate
        # "resolved" value to show alongside it (unlike a metric_b,
        # which has both a label and a live number).
        return f"{label_a}[{val_a_str}] in {expr_b}"
    resolved_b = _resolve_metric_b(row, cond)
    resolved_b_str = f"{resolved_b:.1f}" if isinstance(resolved_b, float) else str(resolved_b)
    operator_symbol = cond.get("operator") or "(no operator)"
    return f"{label_a}[{val_a_str}] {operator_symbol} {expr_b}[{resolved_b_str}]"


def describe_chain_with_values(row, conditions, metric_labels, rule_by_id=None):
    """Like describe_chain, but appends the row's actual current metric
    values to each condition, e.g. '10 WEMA[42.3] > 40 WEMA[39.1]' -- used in
    the alert preview so you can see why a condition is/isn't true."""
    parts = []
    for i, cond in enumerate(conditions):
        prefix = "" if i == 0 else f" {cond.get('logic', 'AND')} "
        parts.append(f"{prefix}{_item_with_values(row, cond, metric_labels, rule_by_id)}")
    return "".join(parts)
