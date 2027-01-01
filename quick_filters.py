"""The Filters panel's one-column-at-a-time filters (owner, 2026-12-04).

Nothing is listed up front: the user picks ONE column, the panel shows the control that fits it, and
the result is a small "spec" kept in session state per tab. Four kinds:

* ``cat``   -- a column with a fixed value set (Trend, Expert Take, Conviction, Sentiment...): any of the
               picked values (several allowed).
* ``num``   -- a number column (RSI, RS, P/E, returns...): an operator and one number.
* ``ema``   -- "Price vs <average>": the close Above or Below one of the six moving averages.
* ``stage`` -- the CURRENT Stage as S1..S4 (``stage_analysis.stage_code``), whatever the label's wording.
* ``wrap``  -- one of the owner's Wrap scans (owner, 2026-12-19), Yes (matched it) or No: one menu entry per scan,
               named from the uploaded export (``stage_analysis.wrap_scan_names``), never from the code. Evaluated
               by ``filters.wrap_scan_matches``; saved as a ``{"type": "wrap_scan"}`` chain item.

Specs are ANDed, except that a spec after the first can be joined to the one above with OR (owner, 2026-12-04):
a run of OR-joined specs is a group, any one of which is enough, and the groups are ANDed -- ``Stage is S2 AND
(RSI-D > 60 OR RS-W > 10) AND P/E < 30``. Each spec carries a stable ``id`` (list rows are keyed by it, never by
position) and a ``join`` ("AND" | "OR"; absent reads as AND). ``to_conditions`` writes the same thing as chain
items for a saved scan: an OR group is one ``{"type": "any"}`` item, a Stage spec a ``{"type": "stage"}`` item,
so the panel, Advanced filters, scans and the nightly alert job share ``filters.passes_filter_chain``. Evaluation goes through ``filters.passes_filter`` wherever the engine can say it, so a
panel filter and a custom filter / alert rule on the same column cannot disagree; the only code of its own
is the Stage code and the Above / Below pair. A missing value fails the filter (fails closed, like the
engine). Stdlib only, no Streamlit, so the checks can run it directly.
"""

import uuid

from filters import (CATEGORICAL_METRICS, TEXT_METRICS, WRAP_SCAN_PREFIX, parse_number_text, passes_filter,
                     wrap_scan_matches)
from stage_analysis import STAGE_CODES, stage_code

# The six moving averages the old panel had Above / Below boxes for (row field names).
EMA_KEYS = ("ema10", "ema20", "ema40", "ema10_daily", "ema50", "ema200")
STAGE_KEY = "stage"
# What the menu adds to a week count's label, so it says what it counts (owner, 2026-12-04): the weekly export gives the
# weeks in any stage, the TheWrap export only a Stage 2 run's. The app offers the one the stored upload has.
WEEKS_MEANING = {"weeks_in_stage": "weeks in the current stage", "stage_weeks": "weeks in the Stage 2 run"}
NUM_OPERATORS = [">", ">=", "<", "<=", "=="]
EMA_SIDES = ["Above", "Below"]
WRAP_ANSWERS = ["Yes", "No"]
WRAP_COUNT_KEY = "wrap_match_count"
KINDS = ("cat", "num", "ema", "stage", "wrap")


def new_id():
    """A short stable id for one spec: the panel keys each list row's widgets by it, so removing a row never
    hands its widgets' state to the row below."""
    return uuid.uuid4().hex[:8]


def column_choices(filterable_metrics, wrap_names=()):
    """[(menu label, kind, metric key)] in the registry's order: one entry per filterable column.

    The six average levels become "Price vs <label>" (Above / Below) -- the level itself is rarely what
    anyone filters on; Stage becomes its S1..S4 form; text-only columns (notes, company name) are left
    out, the ticker search covers them. Every other categorical is ``cat``, every remaining one ``num``.
    Each Wrap scan in `wrap_names` is a ``wrap`` entry ("Wrap scan: <name>", the key being the scan's name),
    right after Wrap Match Count (at the end when that column is not offered)."""
    wraps = [(f"{WRAP_SCAN_PREFIX}{n}", "wrap", n) for n in dict.fromkeys(wrap_names or []) if str(n).strip()]
    out = []
    for label, key in filterable_metrics.items():
        if key in EMA_KEYS:
            out.append((f"Price vs {label}", "ema", key))
        elif key == STAGE_KEY:
            out.append(("Stage (S1-S4)", "stage", key))
        elif key in CATEGORICAL_METRICS:
            out.append((label, "cat", key))
        elif key in TEXT_METRICS:
            continue
        elif key in WEEKS_MEANING:
            out.append((f"{label} ({WEEKS_MEANING[key]})", "num", key))
        else:
            out.append((label, "num", key))
        if key == WRAP_COUNT_KEY:
            out.extend(wraps)
            wraps = []
    return out + wraps


def options_for(kind, key):
    """The picklable values of a ``cat`` / ``stage`` column."""
    if kind == "stage":
        return list(STAGE_CODES)
    return list(CATEGORICAL_METRICS.get(key, []))


def make_cat(label, key, values, kind="cat"):
    """(spec, error). An empty pick is an error, never a filter that matches everything."""
    values = [v for v in (values or [])]
    if not values:
        return None, "Pick at least one value."
    return {"kind": kind, "metric": key, "label": label, "values": values, "id": new_id(), "join": "AND"}, None


def make_num(label, key, operator, text):
    """(spec, error). ``text`` is read like a typed threshold anywhere else (1,000,000, 5%, 10L, 2Cr)."""
    if operator not in NUM_OPERATORS:
        return None, "Pick an operator."
    number = parse_number_text(text)
    if number is None:
        return None, f"\"{(text or '').strip()}\" is not a number. Type e.g. 45, 1,000,000, 5%, 10L or 2Cr."
    return {"kind": "num", "metric": key, "label": label, "op": operator, "value": number, "id": new_id(),
            "join": "AND"}, None


def make_wrap(label, name, answer):
    """(spec, error) for one Wrap scan: Yes = matched it, No = was checked and did not."""
    if answer not in WRAP_ANSWERS:
        return None, "Pick Yes or No."
    if not str(name or "").strip():
        return None, "Pick a scan."
    return {"kind": "wrap", "metric": "wrap_scans", "name": name, "label": label, "matched": answer == "Yes",
            "id": new_id(), "join": "AND"}, None


def make_ema(label, key, side):
    if side not in EMA_SIDES:
        return None, "Pick Above or Below."
    return {"kind": "ema", "metric": key, "label": label, "side": side, "id": new_id(), "join": "AND"}, None


def describe(spec):
    kind = spec.get("kind")
    label = spec.get("label") or spec.get("metric") or "(column)"
    if kind in ("cat", "stage"):
        return f"{label} is " + " / ".join(str(v) for v in spec.get("values", []))
    if kind == "num":
        value = spec.get("value")
        shown = int(value) if isinstance(value, float) and value.is_integer() else value
        return f"{label} {spec.get('op')} {shown}"
    if kind == "ema":
        return f"{label}: {spec.get('side')}"
    if kind == "wrap":
        return f"{label} is {'Yes' if spec.get('matched', True) else 'No'}"
    return label


def passes(row, spec):
    """One spec against one row. A missing value fails; a malformed spec fails (never raises)."""
    kind = spec.get("kind")
    key = spec.get("metric")
    if kind == "stage":
        return stage_code(row.get(STAGE_KEY)) in (spec.get("values") or [])
    if kind == "wrap":
        return wrap_scan_matches(row, spec.get("name"), spec.get("matched", True))
    if kind == "cat":
        return passes_filter(row, {"metric_a": key, "operator": "in", "compare_type": "value",
                                   "value": list(spec.get("values") or [])})
    if kind == "num":
        return passes_filter(row, {"metric_a": key, "operator": spec.get("op"), "compare_type": "value",
                                   "value": spec.get("value")})
    if kind == "ema":
        # Above = not below, exactly the old boxes: the close at or over the average.
        op = ">=" if spec.get("side") == "Above" else "<"
        return passes_filter(row, {"metric_a": "last_close", "operator": op, "compare_type": "metric",
                                   "metric_b": key})
    return False


def groups(specs):
    """Specs as runs: a spec joined to the one above with OR belongs to that one's group; every other spec
    starts a new group. The first spec's join means nothing."""
    out = []
    for i, spec in enumerate(specs or []):
        if out and i > 0 and spec.get("join") == "OR":
            out[-1].append(spec)
        else:
            out.append([spec])
    return out


def passes_all(row, specs):
    """All groups true, a group being true when any of its specs is."""
    return all(any(passes(row, s) for s in group) for group in groups(specs))


def normalize_joins(specs):
    """Copies of the specs with every join AND or OR, the first one AND. Run after any add or remove: removing
    the first of [A, B(OR), C] would otherwise leave B starting the list with an OR that reads as nothing."""
    out = []
    for i, spec in enumerate(specs or []):
        join = spec.get("join") if i > 0 and spec.get("join") == "OR" else "AND"
        out.append(dict(spec, join=join))
    return out


def clean_specs(raw):
    """Session state is plain data a hand-edit or an older version could leave odd: keep only dicts of a known
    kind, give each an id (an older one has none), and normalise the joins. Returns copies."""
    kept = [dict(s) for s in (raw or []) if isinstance(s, dict) and s.get("kind") in KINDS]
    for spec in kept:
        if not spec.get("id"):
            spec["id"] = new_id()
    return normalize_joins(kept)


def _leaf(spec):
    """One spec as a chain item (see to_conditions)."""
    kind, key = spec.get("kind"), spec.get("metric")
    if kind == "stage":
        return {"type": "stage", "values": list(spec.get("values") or [])}
    if kind == "wrap":
        return {"type": "wrap_scan", "name": spec.get("name"), "matched": bool(spec.get("matched", True))}
    if kind == "cat":
        return {"metric_a": key, "operator": "in", "compare_type": "value", "value": list(spec.get("values") or [])}
    if kind == "ema":
        return {"metric_a": "last_close", "operator": ">=" if spec.get("side") == "Above" else "<",
                "compare_type": "metric", "metric_b": key}
    return {"metric_a": key, "operator": spec.get("op"), "compare_type": "value", "value": spec.get("value")}


def to_conditions(specs):
    """The specs as a condition chain for a saved scan: one item per group, ANDed. A lone spec is its plain
    condition (a Stage spec a stage item); a group of several is one {"type": "any"} item."""
    out = []
    for group in groups(specs):
        leaves = [_leaf(s) for s in group]
        item = leaves[0] if len(leaves) == 1 else {"type": "any", "conditions": leaves}
        out.append(dict(item, logic="AND"))
    return out


def describe_all(specs):
    """'Stage is S2 AND (RSI-D > 60 OR RS-W > 10) AND P/E < 30'; empty when there are none."""
    parts = []
    for group in groups(specs):
        text = " OR ".join(describe(s) for s in group)
        parts.append(f"({text})" if len(group) > 1 else text)
    return " AND ".join(parts)


def _name_key(name):
    """A name as compared for duplicates: case and runs of spaces ignored, so "My  scan" and "my scan" are one."""
    return " ".join(str(name or "").split()).lower()


def scan_rule(specs, name, scope, existing_names, schedule):
    """(rule, error): the panel's filters as an Alert Rule that is a SCAN -- ``schedule`` is the caller's
    "Scan only" schedule (alerts' own shape, passed in so this module stays stdlib-only), so it never pings
    Discord, yet it shows in every tab's "Filter by Saved Scans / Alerts" and on the Alert Rules tab. A name is
    required and may not repeat one already in use (case and runs of spaces ignored): a silent overwrite would
    replace a scan the owner may already filter by or alert on."""
    name = (name or "").strip()
    if not specs:
        return None, "Add at least one filter first."
    if not name:
        return None, "Name the scan first."
    if _name_key(name) in {_name_key(n) for n in (existing_names or [])}:
        return None, f'A rule named "{name}" already exists -- pick another name.'
    return {
        "id": new_id(), "name": name, "scope": scope, "conditions": to_conditions(specs), "enabled": True,
        "schedule": dict(schedule), "color": None, "notify_mode": "incremental",
    }, None
