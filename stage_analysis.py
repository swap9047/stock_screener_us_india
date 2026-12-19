"""
Stage Analysis: the sidebar CSV upload and the columns it feeds.

The indicator runs outside this app; its screener export is uploaded here and
stored per ticker in stage_analysis.json. Every value is read off the latest FULL CLOSED
week (the indicator is weekly), so it only changes once a week: upload after a week closes. Nothing is computed -- the file is the
source, so every value is exactly what the indicator showed.

The export's header is: Ticker, Exchange, Watchlists, Close, Stage, RS, Benchmark,
MOM, AvgVol, MCap, Fast, Med, Slow, Beta, Bal, CE, PEAD, Scans, Scan Count,
Curr Mgmt Sentiment, Curr Results, Prev Mgmt Sentiment, Prev Results (the last six since
the 2026-11-29 export), Target Avg, Target Median, Target Min, Target Max, Analysts, Target Upside %
(the last six since the 2026-12-08 export), then one column per Wrap scan (a tick or blank), Wrap Match Count and
wrap_combined_scans (since the 2026-12-19 export). Five of the first set and all of the others become columns (plus three
parts of the Stage cell, offered hidden):

  Stage  "S1 - S2 (Developing 8P)"  = previous stage - current stage (confidence,
         weeks in that stage; the "P" is a weekly bar). Read as previous-then-current because at the first
         upload it agreed with the screener's own Trend on every row (an Uptrend row ended in S2 and
         a Strong Downtrend row in S4); it is a weekly read, so it does not always (on 2026-10-31,
         12 Uptrend rows sat in S3/S4). "S? - S?" is a ticker with too little history.
  MOM    Strong / Recovering / Weakening / Weak, with an arrow.
  CE     Cheat Entry, Yes / No.
  PEAD   Post-earnings announcement drift: Strong / Mod / Weak / No.
  Scans / Scan Count  the screening scans the stock passes ("Scan A, Scan B, ...") and how many
         (owner, 2026-11-29). Scans is kept as a list and shown as its first two names plus "+N", the whole
         list on hover; it is display-only (35 names that change with the indicator are no fixed value
         list), and sorts by the count.
  Curr / Prev Mgmt Sentiment, Curr / Prev Results  the indicator's reading of management's tone on the
         latest and the previous earnings call (Bullish ... Bearish) and of the results themselves
         (Excellent ... Poor) -- the words as exported (owner, 2026-11-29). A cell outside the lists
         below is reported in the upload preview, never guessed at; blank when the export had none
         (a US listing with no call, a company that has not reported).
  Target Avg / Median / Min / Max, Analysts, Target Upside %  the analysts' price target (the mean, the median
         and the range, in the stock's own currency), how many analysts stand behind it, and the mean's distance
         from the price (owner, 2026-12-09). Blank when no analyst covers the stock (about one row in six on the
         first export, a US listing or an Indian one). Target Upside % is NOT taken from the export: it is worked
         out live from Target Avg and the row's own last close (`live_target_upside`), because the export's figure
         is as of its Close and goes stale between uploads; the export's figure stands in only for a row with no
         close of its own. A cell that is not a number is dropped and named in the upload preview.
  Wrap Scans / Wrap Match Count  the owner's own scans (owner, 2026-12-19): the export carries one column per scan,
         a tick where the stock matched it, then how many it matched and the same names as one comma list
         (wrap_combined_scans). The list is read first, the ticks fill in a name it lacks; a column counts as a
         scan when its header is none of the known columns and its cells are only ticks or blank (see
         wrap_scan_headers), so no scan name is written here -- this repo is public, and a scan added or renamed
         upstream is picked up without a code change. The names in order are kept in the file's meta
         (`wrap_scan_names`), so the Filters panel offers each scan as its own Yes / No filter
         (filters._passes_item's {"type": "wrap_scan"} item), a scan no stock matched this week included. A row
         the export lists with no tick has an empty list and a count of 0 (it was checked and matched none); a
         row from an upload without these columns has neither (blank, and every Wrap filter fails on it).
  AvgVol "281.83Cr Stable": an average-volume figure and the indicator's word for where
         volume is heading. Only the WORD is kept (owner, 2026-11-05: "without numbers"):
         Explosive / Rising / Stable / Declining / Drying Up, shown as Stage Vol. The
         figure is dropped, as is the arrow some labels carry ("Explosive \u2191\u2191"), so
         a filter sees five values. It is the indicator's reading, not the screener's own
         10D/100D Vol Trend, which stays as it was.

The export carries bare symbols ("AARTIPHARM", "KMEW") and an exchange, while the
screener's tickers carry Yahoo suffixes ("AARTIPHARM.NS", "KMEW.BO"). A row is matched
against the tickers the watchlists actually hold -- NSE <-> .NS, BSE <-> .BO, any
other exchange <-> no suffix -- instead of guessing a suffix, and what matches
nothing is reported back, never dropped silently.

Stdlib only (json_store, csv, re): the nightly alert job imports this through
stock_data.apply_view_fields_to_rows.
"""

import csv
import io
import math
import os
import re
from datetime import datetime, timezone

from json_store import atomic_write_json, read_json_strict

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
STAGE_ANALYSIS_FILE = os.path.join(SCRIPT_DIR, "stage_analysis.json")

STAGE_NAMES = {"1": "Accumulation", "2": "Advancing", "3": "Distribution", "4": "Decline"}

# Every categorical is declared best-first (AGENTS.md, "Sorting"), so Top->Bottom
# reads the same on every column. Stages run in the order a stock is worth holding:
# advancing, then basing, then topping, then declining.
STAGE_VALUES = ["S2 Advancing", "S1 Accumulation", "S3 Distribution", "S4 Decline", "Unknown"]
# The Filters panel's Stage choices (owner, 2026-12-04): the stock's CURRENT stage as S1..S4, whatever the label's
# wording ("S2 Advancing" -> "S2"). A row with no Stage, or "Unknown", has no code, so it shows only while the filter is
# empty.
STAGE_CODES = ["S1", "S2", "S3", "S4"]


def stage_code(stage):
    """"S1".."S4" for a Stage label such as "S2 Advancing", else None (blank, "Unknown", anything unrecognised)."""
    head = str(stage or "").strip()[:2].upper()
    return head if head in STAGE_CODES else None


STAGE_CONF_VALUES = ["Mature", "Established", "Developing", "New"]
STAGE_MOM_VALUES = ["Strong ↑", "Recovering ↑", "Weakening ↓", "Weak ↓"]
CE_VALUES = ["Yes", "No"]
PEAD_VALUES = ["Strong", "Mod", "Weak", "No"]
# Best-first like every categorical: a volume surge, then growing, flat, shrinking and
# dried-up volume.
STAGE_VOL_VALUES = ["Explosive", "Rising", "Stable", "Declining", "Drying Up"]

# Management's tone and the results' quality, best-first like every categorical (the export's own words;
# "Poor" also turns up under sentiment and "Neutral" under results, one stock each on 2026-11-29, so
# both lists carry them where they rank). "Pending" is a results cell the indicator prints as "pending"
# (not reported yet): last, and read case-insensitively.
MGMT_VALUES = ["Bullish", "Optimistic", "Neutral", "Cautious", "Bearish", "Poor"]
RESULT_VALUES = ["Excellent", "Strong", "Average", "Neutral", "Weak", "Poor", "Pending"]

# row field -> the values it may hold, for filters.CATEGORICAL_METRICS. stage_weeks
# and scan_count are counts and scans a list of names, so they are not here.
CATEGORICAL_FIELDS = {
    "stage": STAGE_VALUES,
    "stage_prev": STAGE_VALUES,
    "stage_conf": STAGE_CONF_VALUES,
    "stage_mom": STAGE_MOM_VALUES,
    "cheat_entry": CE_VALUES,
    "pead": PEAD_VALUES,
    "stage_vol": STAGE_VOL_VALUES,
    "curr_result": RESULT_VALUES,
    "curr_mgmt": MGMT_VALUES,
    "prev_result": RESULT_VALUES,
    "prev_mgmt": MGMT_VALUES,
}

# The fields a stored ticker entry carries, in the order they are attached to rows.
ROW_FIELDS = ("stage", "stage_prev", "stage_conf", "stage_weeks", "stage_mom", "cheat_entry", "pead", "stage_vol",
              "scans", "scan_count", "curr_result", "curr_mgmt", "prev_result", "prev_mgmt",
              "target_avg", "target_median", "target_min", "target_max", "analysts", "target_upside",
              "wrap_scans", "wrap_match_count")

# (row field, column label) in display order. ONE list, so the table's column
# registry (app.build_column_defs) and the filter registry
# (stock_data.get_filterable_metrics) cannot spell a label differently -- the glossary
# and the condition builder's captions resolve through those labels. The first four
# show by default, right after Sentiment; the other three are the parts of the Stage
# cell, offered hidden.
COLUMN_DEFS = [
    ("stage", "Stage"),
    ("stage_mom", "Stage Mom"),
    ("cheat_entry", "CE"),
    ("pead", "PEAD"),
    ("stage_vol", "Stage Vol"),
    # The six export columns of 2026-11-29, shown by default right after Stage Vol, in the order the owner
    # asked for: the scans, how many, the latest results and call, then the previous ones.
    ("scans", "Scans"),
    ("scan_count", "Scan Count"),
    ("strength_scans", "Strength Scans"),
    ("curr_result", "Curr Result"),
    ("curr_mgmt", "Curr Mgmt"),
    ("prev_result", "Prev Result"),
    ("prev_mgmt", "Prev Mgmt"),
    # The six analyst-target columns of the 2026-12-08 export (owner, 2026-12-09: show all six), right after Prev Mgmt.
    ("target_avg", "Target Avg"),
    ("target_median", "Target Median"),
    ("target_min", "Target Min"),
    ("target_max", "Target Max"),
    ("analysts", "Analysts"),
    ("target_upside", "Target Upside %"),
    # The owner's Wrap scans (2026-12-19), right after Target Upside %: the names matched and how many.
    ("wrap_scans", "Wrap Scans"),
    ("wrap_match_count", "Wrap Match Count"),
    ("stage_prev", "Prev Stage"),
    ("stage_conf", "Stage Conf"),
    ("stage_weeks", "Stage Weeks"),
]
DEFAULT_VISIBLE_KEYS = ("stage", "stage_mom", "cheat_entry", "pead", "stage_vol",
                        "scans", "scan_count", "strength_scans", "curr_result", "curr_mgmt", "prev_result", "prev_mgmt",
                        "target_avg", "target_median", "target_min", "target_max", "analysts", "target_upside",
                        "wrap_scans", "wrap_match_count")
# Strength Scans (2026-11-29) is not in the export: it is how many of the row's scans are in the owner's strength
# group (conviction.strength_scan_count), attached by stock_data.apply_view_fields_to_rows, not by apply_stage_to_rows.
DERIVED_KEYS = ("strength_scans",)
DEFAULT_HIDDEN_LABELS = {"Prev Stage", "Stage Conf", "Stage Weeks"}
# The columns added after Stage Vol on 2026-11-29, in display order (a saved column layout gets them once).
EXPORT_COLUMN_KEYS = ("scans", "scan_count", "curr_result", "curr_mgmt", "prev_result", "prev_mgmt")
# The columns added after Prev Mgmt on 2026-12-09, in display order (a saved column layout gets them once).
TARGET_COLUMN_KEYS = ("target_avg", "target_median", "target_min", "target_max", "analysts", "target_upside")
# The columns added after Target Upside % on 2026-12-19 (a saved column layout gets them once).
WRAP_COLUMN_KEYS = ("wrap_scans", "wrap_match_count")
# Shown but not filterable: Scans is a list of names, 35 of them today and changing with the indicator, so
# there is no fixed value list to pick from and no operator that fits (Scan Count is the number to filter on).
# Wrap Scans likewise: its count is a metric, and each scan is a Yes / No filter of its own ({"type": "wrap_scan"}).
DISPLAY_ONLY_KEYS = ("scans", "wrap_scans")
METRIC_LABELS = {label: key for key, label in COLUMN_DEFS if key not in DISPLAY_ONLY_KEYS}

_STAGE_CELL = re.compile(r"^S([1-4?])\s*-\s*S([1-4?])\s*\(\s*([A-Za-z]+)\s+(\d+)\s*P\s*\)$")


def _stage_label(digit):
    return f"S{digit} {STAGE_NAMES[digit]}" if digit in STAGE_NAMES else "Unknown"


def _clean(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def parse_avg_vol_label(text):
    """The volume WORD of an export's AvgVol cell, or None when it is not one of
    STAGE_VOL_VALUES. "281.83Cr Stable" -> "Stable", "85.13M Rising" -> "Rising",
    "66.97Cr Explosive \u2191\u2191" -> "Explosive", "12.4B Drying Up" -> "Drying Up".
    The leading figure (a number with its unit, one token) and any arrow are dropped;
    the match is case-insensitive. A cell that is only the word is read too."""
    t = _clean(text)
    m = re.match(r"^\S*\d\S*\s+(.+)$", t)
    word = re.sub(r"[^A-Za-z ]", "", m.group(1) if m else t)
    word = _clean(word).lower()
    for value in STAGE_VOL_VALUES:
        if word == value.lower():
            return value
    return None


def parse_word(text, vocab):
    """The canonical value of `text` in `vocab` (case-insensitive: the export writes "pending" in lower
    case), or None for a blank or an unknown word -- the caller tells the two apart by whether `text` was
    empty, so a renamed label upstream is reported instead of silently matching nothing."""
    t = _clean(text).lower()
    for value in vocab:
        if t == value.lower():
            return value
    return None


def parse_scans(text):
    """The scan names of a "Scans" cell as a list, in the order written ("Scan A, Scan B" ->
    ["Scan A", "Scan B"]); a blank cell is an empty list. Names carry no commas of their own
    (checked on the 2026-11-29 export, 35 names), so a comma separates them. Duplicates are dropped."""
    names = []
    for part in str(text or "").split(","):
        name = _clean(part)
        if name and name not in names:
            names.append(name)
    return names


def parse_scan_count(text, scans):
    """The "Scan Count" cell as an int, or None when the export has none for this ticker (every US row
    on 2026-11-29: the scans run on Indian stocks only). A cell that is not a whole number falls back to
    the length of the scan list, which the export keeps equal to it."""
    t = _clean(text)
    if re.fullmatch(r"\d+", t):
        return int(t)
    return len(scans) if scans else None


# The Wrap scans' own columns (2026-12-19). Every header the export is known to carry, lower-cased: a column that
# is none of these and holds only ticks (or blanks) is a scan (wrap_scan_headers). "market" / "watchlist" /
# "match count" are the spellings of the separate scans export the owner merged in by hand on 2026-12-19.
WRAP_COUNT_HEADER = "wrap match count"
WRAP_LIST_HEADER = "wrap_combined_scans"
KNOWN_HEADERS = frozenset({
    "ticker", "exchange", "market", "watchlists", "watchlist", "close", "stage", "rs", "benchmark", "mom", "avgvol",
    "mcap", "fast", "med", "slow", "beta", "bal", "ce", "pead", "scans", "scan count", "curr mgmt sentiment",
    "curr results", "prev mgmt sentiment", "prev results", "target avg", "target median", "target min", "target max",
    "analysts", "target upside %", WRAP_COUNT_HEADER, "match count", WRAP_LIST_HEADER,
})
TICK_MARKS = frozenset({"\u2713", "\u2714", "\u2714\ufe0f", "\u2611", "\u2611\ufe0f", "\u2705"})


def is_tick(text):
    """True for a ticked cell (a check mark, the way the export marks a matched scan)."""
    return _clean(text) in TICK_MARKS


def wrap_scan_headers(fieldnames, rows):
    """The headers of the Wrap scan columns, in file order: a header that is none of KNOWN_HEADERS whose cells are
    all ticks or blank, at least one ticked -- or all blank but sitting between two such ticked columns (a scan
    nobody matched this week is still a scan). A column with any other value (a number, a word) is not one."""
    candidates = []
    for i, header in enumerate(fieldnames or []):
        name = _clean(header)
        if not name or name.lower() in KNOWN_HEADERS:
            continue
        cells = [_clean(r.get(header)) for r in rows]
        if any(c and not is_tick(c) for c in cells):
            continue
        candidates.append((i, header, any(cells)))
    ticked = [i for i, _h, hit in candidates if hit]
    if not ticked:
        return []
    return [h for i, h, hit in candidates if hit or ticked[0] < i < ticked[-1]]


def parse_wrap_count(text, names):
    """The Wrap Match Count cell as an int; a blank or not-a-whole-number cell falls back to how many names the row
    has (the export keeps the two equal)."""
    t = _clean(text)
    return int(t) if re.fullmatch(r"\d+", t) else len(names)


def wrap_scan_names(data):
    """Every Wrap scan name the stored upload knows, in the export's order: the meta's list (written by
    merge_upload), then any name a stored ticker carries that the list lacks (an older entry). For the Filters
    panel's one-filter-per-scan menu."""
    data = data or {}
    names = [n for n in ((data.get("meta") or {}).get("wrap_scan_names") or []) if isinstance(n, str) and n.strip()]
    for entry in (data.get("tickers") or {}).values():
        for n in ((entry or {}).get("wrap_scans") or []) if isinstance(entry, dict) else []:
            if isinstance(n, str) and n.strip() and n.lower() not in {x.lower() for x in names}:
                names.append(n)
    return names


def _finite(value):
    """`value` as a finite float, or None (a bool, a string that is not a number, nan and inf are all None)."""
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def parse_target_price(text):
    """An analyst target's cell as a float, or None: "1,919.70" -> 1919.7, "$257.57" and "\u20b92,067.67" read
    as numbers. Blank, a word and a figure that is not positive are None (a target is a price)."""
    t = re.sub(r"[\s,$\u20b9\u00a3\u20ac]", "", _clean(text))
    if not re.fullmatch(r"\d+(?:\.\d+)?", t):
        return None
    number = float(t)
    return number if number > 0 else None


def parse_analysts(text):
    """The analyst count as an int, or None (blank, or not a whole number)."""
    t = _clean(text).replace(",", "")
    return int(t) if re.fullmatch(r"\d+", t) else None


def parse_signed_percent(text):
    """"+4.4%" -> 4.4, "-20.8%" -> -20.8, "12" -> 12.0; blank or not a number -> None."""
    t = _clean(text).replace(",", "").rstrip("%").strip()
    if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", t):
        return None
    return float(t)


def live_target_upside(row):
    """Target Upside % for `row`: the mean target over the row's own last close, in percent to one decimal
    (+10.6 = the target is 10.6% above the price). Worked out here, not read from the export, because the
    export's figure is as of its Close and goes stale between weekly uploads (owner, 2026-12-09). A row with
    no usable target or close keeps the export's stored figure (or None): the screener has nothing better.
    Never raises."""
    avg, close = _finite(row.get("target_avg")), _finite(row.get("last_close"))
    if avg and avg > 0 and close and close > 0:
        return round((avg / close - 1) * 100, 1)
    return _finite(row.get("target_upside"))


def parse_stage_cell(text):
    """{"stage", "stage_prev", "stage_conf", "stage_weeks"} from a cell like
    "S1 - S2 (Developing 8P)", or None if it is not that shape. A "S? - S?" cell is
    an Unknown stage with no confidence or weeks: the "(Mature 0P)" the export
    prints beside it describes nothing."""
    m = _STAGE_CELL.match(_clean(text))
    if not m:
        return None
    prev, cur, conf, weeks = m.groups()
    if cur == "?":
        return {"stage": "Unknown", "stage_prev": _stage_label(prev),
                "stage_conf": None, "stage_weeks": None}
    conf = conf.capitalize()
    return {
        "stage": _stage_label(cur),
        "stage_prev": _stage_label(prev),
        "stage_conf": conf if conf in STAGE_CONF_VALUES else None,
        "stage_weeks": int(weeks),
    }


def stage_label(row):
    """The Stage cell's text: everything the export's Stage cell said, previous stage
    first -- "S1 → S2 Advancing · Developing 8w". The parts stay separate fields on the
    row (that is what filters and sorting read); this is only how they are shown. A
    ticker no upload covers is a dash, a stage the indicator could not place "Unknown"."""
    stage = row.get("stage")
    if not stage:
        return "—"
    if stage == "Unknown":
        return "Unknown"
    prev = (row.get("stage_prev") or "Unknown")[:2] if row.get("stage_prev") != "Unknown" else "S?"
    text = f"{prev} → {stage}"
    detail = " ".join(str(p) for p in (row.get("stage_conf"),
                                       f"{row['stage_weeks']}w" if row.get("stage_weeks") is not None else None) if p)
    return f"{text} · {detail}" if detail else text


def ticker_region(ticker):
    """(bare symbol, region) of a screener ticker: ".NS" is NSE, ".BO" is BSE and a
    ticker with neither suffix is a US/other listing."""
    t = str(ticker or "").strip().upper()
    if t.endswith(".NS"):
        return t[:-3], "NSE"
    if t.endswith(".BO"):
        return t[:-3], "BSE"
    return t, "OTHER"


def _export_region(exchange):
    ex = _clean(exchange).upper()
    return ex if ex in ("NSE", "BSE") else "OTHER"


def parse_stage_csv(raw):
    """Parse an uploaded export.

    Returns (records, report). `records` maps (bare symbol, region) -> the fields of
    ROW_FIELDS; `report` is {"rows", "bad_stage", "bad_values"}: how many data rows
    the file held, how many had a Stage cell that was not understood (skipped), and
    the cells of MOM / CE / PEAD outside their known vocabulary (kept as None, so a
    renamed label upstream shows up here instead of silently matching nothing).

    Raises ValueError when the file cannot be this export (no Ticker or Stage column).
    """
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(raw))
    names = {str(h).strip().lower(): h for h in (reader.fieldnames or [])}
    data_rows = list(reader)
    if "ticker" not in names or "stage" not in names:
        raise ValueError(
            "This is not a Stage Analysis export: it needs a 'Ticker' and a 'Stage' column "
            f"(found: {', '.join(str(h) for h in (reader.fieldnames or [])) or 'no header'})."
        )

    def cell(row, name):
        key = names.get(name)
        return _clean(row.get(key)) if key else ""

    # The Wrap scans (2026-12-19): the tick columns, the count and the combined list. `wrap_order` is every scan name
    # in the export's order (a tick column's header, then any name only the list carries), stored in the meta by
    # merge_upload so the Filters panel can offer each one; `has_wrap` says the file carries them at all.
    wrap_headers = wrap_scan_headers(reader.fieldnames, data_rows)
    wrap_order = [_clean(h) for h in wrap_headers]
    has_wrap = bool(wrap_headers) or WRAP_COUNT_HEADER in names or WRAP_LIST_HEADER in names
    canonical = {n.lower(): n for n in wrap_order}

    records, report = {}, {"rows": 0, "bad_stage": 0, "bad_values": {}, "wrap_scan_names": wrap_order,
                           "wrap_mismatch": 0}
    for row in data_rows:
        symbol = cell(row, "ticker").upper()
        if not symbol:
            continue
        report["rows"] += 1
        parsed = parse_stage_cell(cell(row, "stage"))
        if parsed is None:
            report["bad_stage"] += 1
            continue
        for field, column, vocab in (("stage_mom", "mom", STAGE_MOM_VALUES),
                                     ("cheat_entry", "ce", CE_VALUES),
                                     ("pead", "pead", PEAD_VALUES)):
            value = cell(row, column)
            if value in vocab:
                parsed[field] = value
            else:
                parsed[field] = None
                if value:
                    report["bad_values"].setdefault(column.upper(), set()).add(value)
        # AvgVol is optional (an export from before this column was read, or one
        # without it, simply leaves Stage Vol blank); a word outside the vocabulary
        # is reported like a renamed MOM label, not guessed at.
        avg_vol = cell(row, "avgvol")
        parsed["stage_vol"] = parse_avg_vol_label(avg_vol)
        if avg_vol and parsed["stage_vol"] is None:
            word = re.sub(r"^\S*\d\S*\s+", "", avg_vol)
            report["bad_values"].setdefault("AVGVOL", set()).add(word)
        # The six columns of 2026-11-29 are optional too (an older export lacks them: the fields stay
        # empty and an upload merged over a newer one would blank them, which the preview's counts show).
        scans = parse_scans(cell(row, "scans"))
        parsed["scans"] = scans or None
        parsed["scan_count"] = parse_scan_count(cell(row, "scan count"), scans)
        for field, column, vocab in (("curr_mgmt", "curr mgmt sentiment", MGMT_VALUES),
                                     ("curr_result", "curr results", RESULT_VALUES),
                                     ("prev_mgmt", "prev mgmt sentiment", MGMT_VALUES),
                                     ("prev_result", "prev results", RESULT_VALUES)):
            value = cell(row, column)
            parsed[field] = parse_word(value, vocab)
            if value and parsed[field] is None:
                # Owner, 2026-11-29: a word outside the list is kept as typed (shown uncoloured) and named in
                # the preview, never dropped: a renamed label upstream stays visible instead of vanishing.
                parsed[field] = value
                report["bad_values"].setdefault(column.upper(), set()).add(value)
        # The six analyst-target columns of 2026-12-08 are optional like the six above (an older export leaves them
        # blank). A cell that is not a number is dropped and named in the preview, not stored as text.
        for field, column, reader in (("target_avg", "target avg", parse_target_price),
                                      ("target_median", "target median", parse_target_price),
                                      ("target_min", "target min", parse_target_price),
                                      ("target_max", "target max", parse_target_price),
                                      ("analysts", "analysts", parse_analysts),
                                      ("target_upside", "target upside %", parse_signed_percent)):
            value = cell(row, column)
            parsed[field] = reader(value)
            if value and parsed[field] is None:
                report["bad_values"].setdefault(column.upper(), set()).add(value)
        # The Wrap scans: the combined list first, a ticked name it lacks after it, each name spelt as its column
        # header. A row whose list and ticks disagree is counted for the preview (they agreed on every row of the
        # first export). No Wrap columns in the file: both fields stay None, not [] / 0.
        if has_wrap:
            listed = [canonical.get(n.lower(), n) for n in parse_scans(cell(row, WRAP_LIST_HEADER))]
            ticked = [_clean(h) for h in wrap_headers if is_tick(row.get(h))]
            found = listed + [n for n in ticked if n not in listed]
            if WRAP_LIST_HEADER in names and wrap_headers and set(listed) != set(ticked):
                report["wrap_mismatch"] += 1
            for n in found:
                if n.lower() not in canonical:
                    canonical[n.lower()] = n
                    wrap_order.append(n)
            parsed["wrap_scans"] = found
            parsed["wrap_match_count"] = parse_wrap_count(cell(row, WRAP_COUNT_HEADER), found)
        else:
            parsed["wrap_scans"] = None
            parsed["wrap_match_count"] = None
        records[(symbol, _export_region(cell(row, "exchange")))] = parsed
    report["bad_values"] = {k: sorted(v) for k, v in report["bad_values"].items()}
    return records, report


def match_to_universe(records, universe):
    """Pair parsed records with the tickers the watchlists hold.

    Returns ({ticker: fields}, unmatched, missing): `unmatched` are the export's
    symbols no watchlist holds, `missing` the watchlist tickers the export lacks.
    """
    by_key = {}
    for ticker in universe:
        by_key.setdefault(ticker_region(ticker), ticker)
    matched = {}
    for key, fields in records.items():
        ticker = by_key.get(key)
        if ticker:
            matched[ticker] = dict(fields)
    unmatched = sorted(sym for (sym, _region) in records if (sym, _region) not in by_key)
    missing = sorted(t for k, t in by_key.items() if t not in matched)
    return matched, unmatched, missing


def load_stage_analysis():
    """{"meta": {...}, "tickers": {ticker: fields}}. Raises stock_data.DataFileError on
    a file that exists but will not parse -- the app's preflight names it and stops
    rather than render empty columns and let the next upload overwrite the file."""
    data = read_json_strict(STAGE_ANALYSIS_FILE, {})
    if not isinstance(data, dict):
        data = {}
    tickers = data.get("tickers")
    return {"meta": data.get("meta") if isinstance(data.get("meta"), dict) else {},
            "tickers": tickers if isinstance(tickers, dict) else {}}


def save_stage_analysis(data):
    atomic_write_json(STAGE_ANALYSIS_FILE, data)


def merge_upload(existing, matched, filename="", now=None, wrap_names=None):
    """The file's contents after an upload: every matched ticker replaced, every other
    one kept as it was. Merged rather than replaced so a CSV exported from ONE
    watchlist does not blank the rest; each entry carries the date it was uploaded, so
    an old one is visible as old. `wrap_names` (parse_stage_csv's report["wrap_scan_names"]) becomes the meta's
    list of Wrap scans; an upload without them keeps the previous list."""
    now = now or datetime.now(timezone.utc)
    stamp = now.strftime("%Y-%m-%d")
    tickers = dict(existing.get("tickers") or {})
    for ticker, fields in matched.items():
        tickers[ticker] = {**fields, "uploaded": stamp}
    meta = {"uploaded_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "source": _clean(filename)[:120],
            "tickers_updated": len(matched)}
    kept = list(wrap_names) if wrap_names else list((existing.get("meta") or {}).get("wrap_scan_names") or [])
    if kept:
        meta["wrap_scan_names"] = kept
    return {"meta": meta, "tickers": tickers}


def apply_stage_to_rows(rows, data=None):
    """Attach the Stage Analysis fields to every row, in place. A ticker with no stored
    entry gets None for each (the cell shows a dash and a filter on it fails closed),
    like every other derived field -- never a missing key."""
    tickers = (load_stage_analysis() if data is None else data).get("tickers") or {}
    for row in rows:
        entry = tickers.get(row.get("ticker")) or {}
        for field in ROW_FIELDS:
            row[field] = entry.get(field)
        # Target Upside % at the row's own close (live_target_upside), not the export's, which is as of its Close.
        row["target_upside"] = live_target_upside(row) if entry else None
        row["stage_uploaded"] = entry.get("uploaded")
    return rows


# --- A late upload (owner, 2026-10-31) ----------------------------------------------
# Expert Take is Stage-led since 2026-10-31, and the Stage comes only from this weekly
# upload. A missed week changes nothing on screen by itself -- the verdicts keep using
# the last upload -- so a late one is flagged instead: a red banner at the top of the
# app and a Discord post from the 9 PM ET alerts job (daily-alerts.yml's gate counts it
# as due, so the post goes out once per slot even when no alert rule is due).
# "Late" means more than STAGE_STALE_DAYS old for a stock the watchlists hold: an
# entry for a ticker that left every watchlist is ignored, or it would flag forever.
STAGE_STALE_DAYS = 10


def _upload_day(value):
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None


def upload_status(data, tickers, today=None):
    """How old the Stage of the watchlists' stocks is: {"held", "covered", "stale",
    "oldest", "days"} -- `stale` the held tickers whose entry is more than
    STAGE_STALE_DAYS old, `oldest` / `days` that entry's date and age. A held ticker
    with no entry is not stale (its Expert Take is Pending, which shows)."""
    entries = (data or {}).get("tickers") or {}
    today = today or datetime.now(timezone.utc).date()
    held = list(dict.fromkeys(t for t in tickers if t))
    dated = {t: d for t in held if t in entries and (d := _upload_day((entries[t] or {}).get("uploaded")))}
    stale = sorted(t for t, d in dated.items() if (today - d).days > STAGE_STALE_DAYS)
    oldest = min(dated.values()) if dated else None
    return {"held": len(held), "covered": len(dated), "stale": stale,
            "oldest": oldest, "days": (today - oldest).days if oldest else None}


def late_upload_notice(status):
    """The banner / Discord text when the upload is late, else "". Counts only, no
    tickers (the alerts job's log is public)."""
    if not status["stale"]:
        return ""
    n, covered = len(status["stale"]), status["covered"]
    who = "every watchlist stock" if n == covered else f"{n} of {covered} watchlist stocks"
    return (f"Stage Analysis upload is late: the Stage of {who} is more than {STAGE_STALE_DAYS} days old "
            f"(oldest from {status['oldest']:%d %b %Y}, {status['days']} days ago). Expert Take is still "
            "using it -- upload this week's Stage Analysis CSV in the sidebar's Stage Analysis upload.")


def watchlist_tickers(path=None):
    """Every ticker watchlist.json holds, stdlib only, for the alerts gate (which does not
    install the app's dependencies). A missing file holds none."""
    path = path or os.path.join(SCRIPT_DIR, "watchlist.json")
    if not os.path.exists(path):
        return []
    data = read_json_strict(path, {})
    return [t for tickers in data.values() if isinstance(tickers, list) for t in tickers]
