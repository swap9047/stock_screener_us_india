"""The Filters panel's one-column-at-a-time filters (owner, 2026-12-04).

Nothing is listed up front: the user picks ONE column, the panel shows the control that fits it, and
the result is a small "spec" kept in session state per tab. Four kinds:

* ``cat``   -- a column with a fixed value set (Trend, Expert Take, Conviction, Sentiment...): any of the
               picked values (several allowed).
* ``num``   -- a number column (RSI, RS, P/E, returns...): an operator and one number.
* ``ema``   -- "Price vs <average>": the close Above or Below one of the six moving averages.
* ``stage`` -- the CURRENT Stage as S1..S4 (``stage_analysis.stage_code``), whatever the label's wording.

All specs are ANDed. Evaluation goes through ``filters.passes_filter`` wherever the engine can say it, so a
panel filter and a custom filter / alert rule on the same column cannot disagree; the only code of its own
is the Stage code and the Above / Below pair. A missing value fails the filter (fails closed, like the
engine). Stdlib only, no Streamlit, so the checks can run it directly.
"""

from filters import CATEGORICAL_METRICS, TEXT_METRICS, parse_number_text, passes_filter
from stage_analysis import STAGE_CODES, stage_code

# The six moving averages the old panel had Above / Below boxes for (row field names).
EMA_KEYS = ("ema10", "ema20", "ema40", "ema10_daily", "ema50", "ema200")
STAGE_KEY = "stage"
WEEKS_KEY = "stage_weeks"
NUM_OPERATORS = [">", ">=", "<", "<=", "=="]
EMA_SIDES = ["Above", "Below"]


def column_choices(filterable_metrics):
    """[(menu label, kind, metric key)] in the registry's order: one entry per filterable column.

    The six average levels become "Price vs <label>" (Above / Below) -- the level itself is rarely what
    anyone filters on; Stage becomes its S1..S4 form; text-only columns (notes, company name) are left
    out, the ticker search covers them. Every other categorical is ``cat``, every remaining one ``num``."""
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
        elif key == WEEKS_KEY:
            # The column is headed "Stage Weeks"; the menu says what it counts (owner, 2026-12-04).
            out.append((f"{label} (weeks in current stage)", "num", key))
        else:
            out.append((label, "num", key))
    return out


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
    return {"kind": kind, "metric": key, "label": label, "values": values}, None


def make_num(label, key, operator, text):
    """(spec, error). ``text`` is read like a typed threshold anywhere else (1,000,000, 5%, 10L, 2Cr)."""
    if operator not in NUM_OPERATORS:
        return None, "Pick an operator."
    number = parse_number_text(text)
    if number is None:
        return None, f"\"{(text or '').strip()}\" is not a number. Type e.g. 45, 1,000,000, 5%, 10L or 2Cr."
    return {"kind": "num", "metric": key, "label": label, "op": operator, "value": number}, None


def make_ema(label, key, side):
    if side not in EMA_SIDES:
        return None, "Pick Above or Below."
    return {"kind": "ema", "metric": key, "label": label, "side": side}, None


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
    return label


def passes(row, spec):
    """One spec against one row. A missing value fails; a malformed spec fails (never raises)."""
    kind = spec.get("kind")
    key = spec.get("metric")
    if kind == "stage":
        return stage_code(row.get(STAGE_KEY)) in (spec.get("values") or [])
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


def passes_all(row, specs):
    return all(passes(row, s) for s in (specs or []))


def clean_specs(raw):
    """Session state is plain data a hand-edit or an older version could leave odd: keep only dicts."""
    return [s for s in (raw or []) if isinstance(s, dict) and s.get("kind") in ("cat", "num", "ema", "stage")]
