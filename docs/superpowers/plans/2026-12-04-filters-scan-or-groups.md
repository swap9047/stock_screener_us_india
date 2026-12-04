# Filters panel: one-line rows, OR groups, Save as scan, stays open -- Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Filters panel keeps its box open, shows each criterion and the add row on one line, ANDs criteria by default with OR groups, and can save the filters as a scan.

**Architecture:** Two new composite chain items (`any`, `stage`) in the shared engine `filters.py` next to the existing `rule` item, so panel, Advanced filters, scans and the nightly alert job all evaluate through `passes_filter_chain`. `quick_filters.py` holds specs with an id and a join and converts them to chain items. `app.py` only draws.

**Tech Stack:** Python, Streamlit 1.63 (`AppTest` for render checks), the repo's offline `checks/` suites.

**Spec:** `docs/superpowers/specs/2026-12-04-filters-scan-or-groups-design.md`

## Global Constraints

- Public repo: no real tickers, scan names or model ids anywhere (use `ACME`, `ZED.NS`, `Scan A`).
- `filters.py` and `quick_filters.py` stay stdlib-only; nothing in `stock_data.py` changes (an edit there marks the data snapshot stale).
- A rule with no `any` / `stage` item evaluates and describes exactly as before.
- Widgets keyed per market, and list rows keyed by the spec's `id`, never its position.
- Comments say why; ASCII `--` in comments. Update AGENTS.md and `checks/README.md`.
- Pass `python3 checks/run_all.py` (currently 3497 checks, 0 failing) before each push.

## Review Focus

1. Removing the first criterion while the second is OR-joined: the new first criterion has no join, so it must read AND. Test in Task 2.
2. Removing a middle criterion: neighbours keep their own joins and the groups re-form. Test in Task 2 and Task 3 (row keys follow the id).
3. A malformed or empty `any` item (hand-edited file) fails closed and never raises, in the engine and in every describer. Test in Task 1.
4. A Stage criterion saved in a scan matches only S1-S4 rows and fails a blank / Unknown Stage. Test in Task 1 and Task 4.
5. Saving a scan with a blank name, a duplicate name, or no active filters is refused with a message and writes nothing. Test in Task 4.

---

### Task 1: Engine -- `any` and `stage` chain items

**Files:**
- Modify: `filters.py` (`passes_filter_chain`, `describe_filter`, `describe_chain`, `describe_chain_with_values`, `migrate_condition_keys`)
- Modify: `alerts.py` (`_is_current_condition` ~252, problems loop ~407, `_rule_references` ~488, `rules_using_prior_verdict` ~661, `_metrics_used_in_conditions` ~788)
- Modify: `weekly_wrapup.py` (~148), `app.py` (~1164-1169 rule-in-use check, ~7235 `_rule_haystack`, `render_condition_list` ~2606: edit button disabled for `any` / `stage` with help "Remove and re-add to change this")
- Create: `checks/test_filter_groups_120426.py`

**Interfaces:**
- Produces in `filters.py`:
  - chain items `{"type": "any", "conditions": [<item>, ...], "logic": "AND"}` and `{"type": "stage", "values": ["S2"], "logic": "AND"}`;
  - `flatten_conditions(conditions) -> list[dict]`: every leaf item (metric or `rule` or `stage`), descending into `any`;
  - `leaf_metrics(cond) -> list[str]`: `[metric_a]` (+ `metric_b` when `compare_type == "metric"`) for a metric item, `["stage"]` for a `stage` item, `[]` for a `rule` item.
- `passes_filter_chain(row, conditions, rule_truth=None)` keeps its signature. An `any` is true if ANY inner item is true (items evaluated with the same single-item rules, including `rule` items against `rule_truth`); empty, non-list or non-dict members are False. A `stage` item is true iff `stage_analysis.stage_code(row.get("stage"))` is in `values`.

- [ ] **Step 1: Write failing checks** in `checks/test_filter_groups_120426.py` (copy the header/`check()` style of a neighbouring suite such as `checks/test_filter_picker_120426.py`): chain `[A AND any(B, C) AND stage(S2)]` against four invented rows gives the expected truth table; `any` with `[]`, with `None`, and with a non-dict member returns False without raising; `stage` item with a blank, `"Unknown"` and `"S2 - S2 (Developing 8P)"` stage; `describe_chain` renders `(B OR C)` for the any item and `Stage is S2` for the stage item; `flatten_conditions` / `leaf_metrics` results; `alerts._is_current_condition` accepts both new types (load a rule made only of an `any` item through `alerts.normalize_rule`'s path and assert it is not turned into the "old rule format" stub); `alerts._metrics_used_in_conditions` returns the inner metrics and `"stage"`; `alerts._rule_references` finds a `rule` item inside an `any`; a rule using `PRIOR_VERDICT_METRICS` inside an `any` is reported by `rules_using_prior_verdict`.
- [ ] **Step 2: Run** `python3 checks/test_filter_groups_120426.py`. Expected: FAIL.
- [ ] **Step 3: Implement** the interfaces above in `filters.py`; make the listed `alerts.py` / `weekly_wrapup.py` / `app.py` sites read leaves through `flatten_conditions` / `leaf_metrics` instead of `cond.get("metric_a")` directly; `migrate_condition_keys` migrates leaves too.
- [ ] **Step 4: Run** the new suite and `python3 checks/run_all.py`. Expected: all pass, count rises by the new suite only.
- [ ] **Step 5: Commit** `git add filters.py alerts.py weekly_wrapup.py app.py checks/test_filter_groups_120426.py && git commit -m "Engine: OR-group and Stage chain items"` (with the attribution lines).

### Task 2: `quick_filters` -- ids, joins, groups, conversion

**Files:**
- Modify: `quick_filters.py`
- Modify: `checks/test_filter_picker_120426.py` (existing F2 expectations that build specs by hand keep working: a spec with no `join` reads as AND)
- Create: `checks/test_filter_groups_120426.py` additions (same file as Task 1, new section Q)

**Interfaces:**
- Consumes: Task 1's chain items.
- Produces in `quick_filters.py`:
  - `new_id() -> str` (8 hex chars); `make_cat` / `make_num` / `make_ema` return specs that also carry `"id"` and `"join": "AND"`;
  - `groups(specs) -> list[list[dict]]`: consecutive specs where a spec after the first has `join == "OR"` join the previous spec's group; the first spec's join is ignored;
  - `passes_all(row, specs)`: all groups true, each group true if any member passes (replaces the plain AND);
  - `normalize_joins(specs) -> list[dict]`: returns specs with the first one's `join` set to `"AND"` and any other missing/odd join set to `"AND"`; `clean_specs` calls it and gives a spec without an `id` a fresh one;
  - `to_conditions(specs) -> list[dict]`: chain items, one per group (a one-member group is the plain condition, a larger group is an `any`); `cat` -> `in`, `num` -> operator/value, `ema` -> `last_close` `>=` / `<` `metric_b`, `stage` -> `stage` item; each item `"logic": "AND"`;
  - `describe_all(specs) -> str`: `Stage is S2 AND (RSI-W > 60 OR RS-W > 10) AND P/E < 30`; empty string for none.

- [ ] **Step 1: Write failing checks:** `groups` on `[A, B(OR), C, D(OR), E(OR)]` is `[[A,B],[C,D,E]]`; a first spec with `join: "OR"` is still its own group start; `passes_all` equals `passes_filter_chain(row, to_conditions(specs))` over every combination of 4 specs (mixed kinds, random joins, 12 invented rows including missing values); `describe_all` exact strings for one group, two groups, none; `normalize_joins` after removing the first of `[A, B(OR), C]` leaves `[B(AND), C]`; `clean_specs` drops non-dicts and assigns ids.
- [ ] **Step 2: Run** the suite. Expected: FAIL.
- [ ] **Step 3: Implement** the interfaces above.
- [ ] **Step 4: Run** the new suite, `checks/test_filter_picker_120426.py`, then `run_all.py`. Expected: pass.
- [ ] **Step 5: Commit** `git commit -m "quick_filters: ids, OR groups and chain conversion"`.

### Task 3: Panel -- stays open, one-line rows, OR joins

**Files:**
- Modify: `app.py` (the Filters expander block, ~4818-4874)
- Modify: `checks/test_filter_picker_120426.py` (F3 render checks)

**Interfaces:**
- Consumes: Task 2's `new_id`, `normalize_joins`, `groups`, `describe_all`, `passes_all`.
- Produces: expander title constant `"Filters"`; a caption `"N active"` (plus the `describe_all` summary) directly under the title line outside the expander when specs exist; widget keys `qf_join_{market}_{spec id}`, `qf_rm_{market}_{spec id}`, `qf_add_{market}`, `qf_clear_{market}` (unchanged names where they exist).

- [ ] **Step 1: Write failing checks (AppTest, the F3 harness):** the expander's label is `"Filters"` before and after an add and after a remove; a listed row is a single `st.columns` row of join | text | remove (assert the row's widgets share one columns container and the text has no newline); the add row's column picker, operator / side / value and Add button are in one columns container with collapsed labels; adding a criterion with join OR then reading the filtered table matches `quick_filters.passes_all`; removing a middle row keeps the other rows' joins (keys follow the id); "Clear all filters" empties the list.
- [ ] **Step 2: Run** `python3 checks/test_filter_picker_120426.py`. Expected: FAIL.
- [ ] **Step 3: Implement** in `app.py`: constant title; rows `st.columns([1.1, 8, 0.8])` with a collapsed-label `st.segmented_control`-style AND/OR pill for rows after the first (value written back into the spec in `session_state` in place, no rerun, so the table below uses it in the same run) and a `🗑` remove button; add row `st.columns([3, 1.4, 3.5, 1])` with every label collapsed and placeholders (`Choose a column...`, `is any of` / Above-Below select / operator select, value widget, `＋ Add`); a new criterion defaults to AND (offer the pill on its row, not in the add row). Run `normalize_joins` after every add or remove.
- [ ] **Step 4: Run** the suite and `run_all.py`. Expected: pass. Render once against the real-data harness in the scratchpad (`real/run.py`) and read the HTML for the expander label and the rows.
- [ ] **Step 5: Commit** `git commit -m "Filters panel: stays open, one-line rows, OR joins"`.

### Task 4: Save as scan

**Files:**
- Modify: `quick_filters.py` (`scan_rule`), `app.py` (panel), `checks/test_filter_groups_120426.py`

**Interfaces:**
- Consumes: `alerts.load_rules`, `alerts.save_rules`, Task 2's `to_conditions`.
- Produces: `quick_filters.scan_rule(specs, name, scope, existing_names) -> (rule | None, error | None)`: rule is `{"id": new 8-hex, "name": name.strip(), "scope": scope, "conditions": to_conditions(specs), "enabled": True, "schedule": {"type": "none", "days": list(alerts.DEFAULT_DAYS), "time_et": "21:00"}, "color": None, "notify_mode": "incremental"}`; error text for no specs, a blank name, or a name already used (case-insensitive). The schedule dict is passed in by the caller from `alerts` so `quick_filters` stays stdlib-only and does not import `alerts`.
- Panel: inside the Filters expander, after the list, a one-line row `[name text input | Save as scan]`, shown only when specs exist; on success `save_rules`, queue a flash `Saved scan "<name>"` (shown after the rerun, per the repo's `_queue_flash` rule) and keep the box open; scope is the tab's market key, `"ALL"` on a combined tab.

- [ ] **Step 1: Write failing checks:** `scan_rule` builds the dict above; refused for none / blank / duplicate name (no write); a saved rule loaded back through `alerts.load_rules` keeps its conditions and `schedule.type == "none"`; `passes_filter_chain(row, rule["conditions"])` equals `passes_all(row, specs)` for a spec set with an OR group and a Stage spec; the rule appears in the tab's "Filter by Saved Scans / Alerts" options (AppTest render after saving) and selecting it filters like the panel did; a combined tab saves scope `"ALL"`.
- [ ] **Step 2: Run.** Expected: FAIL.
- [ ] **Step 3: Implement** `scan_rule` and the panel row.
- [ ] **Step 4: Run** the suite and `run_all.py`. Expected: pass. Back up and restore `alerts_config.json` and `column_prefs.json` around AppTest runs that save.
- [ ] **Step 5: Commit** `git commit -m "Filters panel: Save as scan"`.

### Task 5: Docs and final verification

**Files:**
- Modify: `AGENTS.md` (check count; module-map rows for `filters.py` and `quick_filters.py`: the two chain items, joins, Save as scan, constant expander title and why), `checks/README.md`

- [ ] **Step 1:** Update the docs to match the real check count (`run_all.py` prints it) and the behaviour above.
- [ ] **Step 2:** Run `python3 checks/run_all.py`. Expected: 0 failing.
- [ ] **Step 3:** Render the real-data harness once more; confirm the Filters box title is constant, one row per criterion, and a saved scan filters identically.
- [ ] **Step 4:** Commit, push the branch, open the PR (no merge until the owner says).
