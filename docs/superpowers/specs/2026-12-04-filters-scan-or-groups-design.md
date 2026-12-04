# Filters panel: one-line rows, OR groups, Save as scan, stays open

Owner request, 2026-12-04 (follow-up to the Filters panel redesign).

## Intent

The Filters panel should feel like building a scan: criteria on one line each (column, operator, value, remove),
the box staying open while criteria are added, AND by default with a way to OR some of them together, and a way
to keep a set of filters as a scan that the "Filter by Saved Scans / Alerts" picker (and later alerts) can use.

## Goals

1. **Stays open.** Adding, removing or clearing a criterion never collapses the Filters box.
   Cause: the expander's title changed ("Filters" -> "Filters (N active)"), which Streamlit treats as a new
   element. The title is now constant; the active count is shown as a caption beside it.
2. **One line each.**
   * A listed criterion is one row: join (AND/OR) | text | remove.
   * The add row is one line: column | operator (or Above/Below, or "is any of") | value | Add, with collapsed
     labels. Nothing wraps into a second line.
3. **AND by default, OR groups.** Each listed criterion after the first carries a small AND / OR join to the
   one above. Runs of OR-joined criteria form a group; groups are ANDed (OR binds tighter than AND):
   `Stage is S2 AND (RSI-W > 60 OR RS-W > 10) AND P/E < 30`. The text summary shows the parentheses.
4. **Save as scan.** A "Save as scan" control (name field + button) turns the current filters into an Alert Rule
   with `schedule.type = "none"` (Scan only: no Discord, no schedule), scope = this tab, enabled. It then shows
   in "Filter by Saved Scans / Alerts" on every tab and on the Alert Rules tab, which can edit it or turn it
   into an alert later. A scan saved from a combined tab gets scope ALL.

## Non-goals

* Free-form nested parentheses, `(A AND B) OR (C AND D)`. The Advanced filters builder still does left-to-right
  chains for that.
* Editing a criterion in place (remove and re-add; Advanced filters keeps its edit).
* Saving the panel's filters across a reload (still per session, per tab). Only a saved scan persists.

## Approaches considered

1. **Per-condition group tag** on the existing left-to-right chain. Rejected: two separate OR groups cannot be
   written as a left-to-right chain, and old code would silently misread a tagged chain.
2. **A nested OR-group condition** `{"type": "any", "conditions": [...]}` that is one item of the existing
   chain, next to the existing `{"type": "rule"}` item. Chosen (owner: "go with the right design"). Old rules
   are untouched; the chain engine stays the single evaluator for panel, Advanced filters, scans and the nightly
   alert job.
3. **Limit to one OR group** so no engine change is needed. Rejected by the owner.

Stage (S1-S4) could be written as a plain `stage in [...]` condition (the stored value is a label such as
"S2 Advancing"), but that depends on the label's exact wording, so a second small composite item is added: `{"type": "stage", "values": ["S2"]}`, evaluated with
`stage_analysis.stage_code`. This avoids a new column (and the catalog, glossary and publish changes one brings).

## Design

* `filters.py` (shared engine): `passes_filter_chain` evaluates `type: "any"` (True if ANY inner condition is
  true; an empty or malformed group fails closed) and `type: "stage"`; `describe_filter` / `describe_chain` /
  `describe_chain_with_values` render them (an `any` in parentheses). Everything else in the engine and every
  rule without these types behave exactly as before. Inner items of an `any` may be metric conditions, rule
  references or a stage item.
* `alerts.py`: the current-format check (`_is_current_condition`) and anything that walks conditions learn the two
  types, so a saved scan is never read as an "old rule format".
* `app.py` Advanced filters / Alert Rules list: a composite item displays and can be removed or reordered, but not
  edited with the single-condition builder (its edit button is disabled with a hint).
* `quick_filters.py`: a spec gets a stable `id` and a `join` ("AND" | "OR"). `passes_all` groups by `join`.
  `to_conditions(specs)` converts to chain items (cat -> `in`, num -> operator/value, ema -> Close vs average,
  stage -> `stage` item; an OR run -> one `any` item). `describe_all` gives the parenthesised summary.
* `app.py` panel: constant expander title; one-line rows with a per-row join control keyed by the spec id;
  one-line add row; "Save as scan".
* A scan name already in use is refused with a message (no silent overwrite).

## Constraints

Public repo (no real tickers, scan names or model ids in code or docs); `filters.py` stays stdlib-only and shared
with the nightly job; widgets keyed per market and, for list rows, by item id; comments explain why; AGENTS.md
and the checks README updated; all offline checks pass.

## Left to the builder

Exact column widths for the one-line rows; the precise caption wording; how an `any` item shows its text in the
Alert Rules tab.
