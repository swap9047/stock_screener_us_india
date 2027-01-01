"""
Stage Analysis: the sidebar CSV upload and the columns it feeds.

The indicators run outside this app; their screener export is uploaded here and stored per ticker in
stage_analysis.json. Every value is read off the latest FULL CLOSED week (the indicators are weekly), so it only changes
once a week: upload after a week closes. Nothing is computed -- the file is the source, so every value is what the
indicator showed (Target Upside % aside, below).

TWO exports are read, told apart by their Stage column. The weekly one is the TradingView + StockScans export (owner,
2027-01-01: "only this will provide as upload"; also what was uploaded until 2026-12-19). Columns read (header -> field):

  Stage       "S3 - S2 (Established 10P)": the stage before, the stage now, a confidence word, the weeks in it
              -> stage, stage_prev, weeks_in_stage. "S? - S?" (too little history) is "Unknown". The confidence word is
              not kept: it only restates the weeks (New 1-3, Developing 4-8, Established 9-15, Mature 16+).
  MOM         stage_mom, in the words the TheWrap export brought and Expert Take reads: Strong = Accelerating,
              Recovering, Weakening = Losing momentum, Weak = Declining (MOM_ALIASES)
  AvgVol      stage_vol: the word only ("166.5Cr Drying Up"), the screener computes its own volumes
  CE, PEAD    cheat_entry, pead ("Mod" = Moderate, "No" = none; this export gives no direction)
  Scans, Scan Count, Curr / Prev Mgmt Sentiment, Curr / Prev Results, Target Avg / Median / Min / Max, Analysts,
  Target Upside %   as below
  Not read: Watchlists, Close, RS, Benchmark, MCap, Fast, Med, Slow, Beta, Bal (the screener computes its own).

It carries nothing of TheWrap's, and the owner chose to clear what that had filled rather than let last month's buying
scans and credit upgrades go on counting in Sentiment: importing it empties WRAP_FIELDS for EVERY stored stock, in the
file or not, and forgets the Wrap scan names, so their filters go (merge_upload's clear_wrap). The sector, industry and
board stay (KEPT_FIELDS): they hardly change. A column no stock has a value for is not offered (unused_columns).

The TradingView + TheWrap export (owner, 2026-12-19; the only upload until 2027-01-01) is still read, and brings its
columns back: the owner has changed exports three times in a month. A file is that one when it has a wrap_stage column.
Columns read (header -> row field):

  wrap_stage            stage          1..4 -> "S1 Accumulation" .. "S4 Decline"; blank = no reading (Expert Take Pending)
  wrap_weeks_stage2     stage_weeks    weeks in the current Stage 2 run, blank outside Stage 2 ("S2 Weeks")
  wrap_mom_phase        stage_mom      Accelerating / Recovering / Losing momentum / Declining
  wrap_cheat            cheat_entry    Yes / No
  wrap_pead_drift       pead           post-earnings drift, signed (Strong positive .. Strong negative); the unsigned
                                       Strong / Moderate / Weak the export also writes are kept as written
  wrap_vol_trend        stage_vol      Explosive / Rising / Stable / Declining / Drying Up
  stockscans_scans, stockscans_scan_count   scans, scan_count   the screening scans passed and how many (India only)
  Curr / Prev Mgmt Sentiment, Curr / Prev Results, Target Avg / Median / Min / Max, Analysts, Target Upside %
                                       as before (2026-11-29 and 2026-12-09)
  one tick column per Wrap scan, Wrap Match Count, wrap_combined_scans   wrap_scans, wrap_match_count
  wrap_extra_scans, wrap_extra_count   wrap_extra_scans, wrap_extra_count
  wrap_warnings, wrap_warning_count    wrap_warnings, wrap_warning_count
  wrap_stage2_status, wrap_stage2_run_start, wrap_return_stage2_run
                                       wrap_s2_status, wrap_s2_start, wrap_s2_return   the Stage 2 run
  wrap_rs_rank, wrap_rs_band, wrap_rs_trend   wrap_rs_rank, wrap_rs_band, wrap_rs_trend   the export's RS percentile
                                       (0-100) and its words; the screener's own RS columns are separate
  wrap_sector, wrap_industry           wrap_sector, wrap_industry
  wrap_result_date                     wrap_result_date   "4 Nov" or "Nov 12, 2026", stored as YYYY-MM-DD
  wrap_delivery_pct, wrap_asm_esm_gsm, wrap_days_flagged, wrap_board   (India only)

Not read from it, on purpose: Watchlists, Fast, Med, Slow, Beta (the screener computes its own), wrap_mktcap (a bare number
with no unit: crores for India, $ billions for the US), wrap_avg_wkly_value, and wrap_bullish / wrap_bearish /
wrap_net (the signal counts: the export writes them empty since 2026-12-23 and the owner dropped them on 2026-12-26).

A word outside a column's list is kept as typed (shown uncoloured) and named in the upload preview, never guessed at,
so a label renamed upstream stays visible (owner, 2026-11-29: "keep as typed, colour by meaning"); a number that will
not read is dropped and named. Stage is the exception: a cell that is not 1-4 is no stage.

  Scans / Wrap Scans / Wrap Extra Scans / Wrap Warnings  lists, shown as their first two names plus "+N", the whole
         list on hover, display-only (each has a count to filter on). Each WRAP scan is also a Yes / No filter of its
         own (filters' {"type": "wrap_scan"} item): a column counts as a Wrap scan when its header is none of the
         known columns and its cells are only ticks or blank (wrap_scan_headers), so no scan name is written here --
         this repo is public, and a scan added or renamed upstream is picked up without a code change. The names in
         order are kept in the file's meta (`wrap_scan_names`), so a scan no stock matched this week is still
         offered. A row with no tick has an empty list and a count of 0 (checked, matched none).
  Target Upside %  NOT taken from the export: worked out live from Target Avg and the row's own last close
         (`live_target_upside`), because the export's figure is as of its Close and goes stale between uploads; the
         export's figure stands in only for a row with no close of its own.

The export carries bare symbols ("ACME", "ZED") and an exchange, while the
screener's tickers carry Yahoo suffixes ("ACME.NS", "ZED.BO"). A row is matched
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
from datetime import date, datetime, timezone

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


# The momentum phase (wrap_mom_phase), best-first: gaining, turning up, fading, falling.
STAGE_MOM_VALUES = ["Accelerating", "Recovering", "Losing momentum", "Declining"]
# The StockScans export's words for the same four phases (MOM; "Recovering" is the same word in both).
MOM_ALIASES = {"strong": "Accelerating", "weakening": "Losing momentum", "weak": "Declining"}
CE_VALUES = ["Yes", "No"]
# Post-earnings drift (wrap_pead_drift), best-first: the signed words strongest-up to strongest-down, the unsigned
# ones (the export does not say which way) in the middle, strongest first.
PEAD_VALUES = ["Strong positive", "Moderate positive", "Weak positive", "Strong", "Moderate", "Weak",
               "Weak negative", "Moderate negative", "Strong negative"]
# The spellings the export used before it wrote them out (2026-12-18 files), and the StockScans export's "Mod": read as
# the full words.
PEAD_ALIASES = {"mod": "Moderate", "weak pos": "Weak positive", "weak neg": "Weak negative", "mod pos": "Moderate positive",
                "mod neg": "Moderate negative", "strong pos": "Strong positive", "strong neg": "Strong negative"}
# Best-first like every categorical: a volume surge, then growing, flat, shrinking and
# dried-up volume.
STAGE_VOL_VALUES = ["Explosive", "Rising", "Stable", "Declining", "Drying Up"]

# Management's tone and the results' quality, best-first like every categorical (the export's own words;
# "Poor" also turns up under sentiment and "Neutral" under results, one stock each on 2026-11-29, so
# both lists carry them where they rank). "Pending" is a results cell the indicator prints as "pending"
# (not reported yet): last, and read case-insensitively.
MGMT_VALUES = ["Bullish", "Optimistic", "Neutral", "Cautious", "Bearish", "Poor"]
RESULT_VALUES = ["Excellent", "Strong", "Average", "Neutral", "Weak", "Poor", "Pending"]

# The Stage 2 run (wrap_stage2_status), best-first: an unbroken run, one that picked up again, a fresh re-entry, one
# that ended. "none" / "—" / blank (no run) are no value.
S2_STATUS_VALUES = ["Continues trend", "Resumed", "Re-entry", "Removed"]
# The export's RS percentile in words (cut from wrap_rs_rank: Elite 90+, Strong 75-90, ...) and its direction.
RS_BAND_VALUES = ["Elite", "Strong", "Above average", "Below average", "Weak", "Very weak"]
RS_TREND_VALUES = ["Sustained rise", "Rising", "Falling", "Sustained fall"]
BOARD_VALUES = ["Main board", "SME"]
# Cells that mean "nothing here" in the export's word columns.
_NONE_WORDS = {"", "none", "—", "-", "n/a", "na"}

# row field -> the values it may hold, for filters.CATEGORICAL_METRICS. Counts, numbers and lists are not here.
CATEGORICAL_FIELDS = {
    "stage": STAGE_VALUES,
    "stage_mom": STAGE_MOM_VALUES,
    "cheat_entry": CE_VALUES,
    "pead": PEAD_VALUES,
    "stage_vol": STAGE_VOL_VALUES,
    "curr_result": RESULT_VALUES,
    "curr_mgmt": MGMT_VALUES,
    "prev_result": RESULT_VALUES,
    "prev_mgmt": MGMT_VALUES,
    "wrap_s2_status": S2_STATUS_VALUES,
    "wrap_rs_band": RS_BAND_VALUES,
    "wrap_rs_trend": RS_TREND_VALUES,
    "wrap_board": BOARD_VALUES,
}
# Free text a filter can compare with == / != but that has no fixed list (filters.TEXT_METRICS takes them).
TEXT_FIELDS = ("wrap_sector", "wrap_industry", "wrap_asm", "wrap_s2_start", "wrap_result_date")

# The fields a stored ticker entry carries, in the order they are attached to rows.
ROW_FIELDS = ("stage", "stage_prev", "weeks_in_stage", "stage_weeks", "stage_mom", "cheat_entry", "pead", "stage_vol",
              "scans", "scan_count", "curr_result", "curr_mgmt", "prev_result", "prev_mgmt",
              "target_avg", "target_median", "target_min", "target_max", "analysts", "target_upside",
              "wrap_scans", "wrap_match_count", "wrap_extra_scans", "wrap_extra_count",
              "wrap_warnings", "wrap_warning_count", "wrap_s2_status", "wrap_s2_start", "wrap_s2_return",
              "wrap_rs_rank", "wrap_rs_band", "wrap_rs_trend",
              "wrap_sector", "wrap_industry", "wrap_result_date", "wrap_delivery_pct", "wrap_asm",
              "wrap_days_flagged", "wrap_board")
# What only the TheWrap export fills (stage_weeks is its Stage 2 run's count: the StockScans export's weeks, which it
# gives for any stage, are weeks_in_stage -- one field for both would have read "S2 Weeks: 12" on a Stage 4 stock, and
# the research library prints stage_weeks as "Stage 2 run 12 weeks"), and what of it a StockScans import leaves alone.
WRAP_FIELDS = ("stage_weeks",) + tuple(f for f in ROW_FIELDS if f.startswith("wrap_"))
KEPT_FIELDS = ("wrap_sector", "wrap_industry", "wrap_board")

# (row field, column label) in display order. ONE list, so the table's column
# registry (app.build_column_defs) and the filter registry
# (stock_data.get_filterable_metrics) cannot spell a label differently -- the glossary
# and the condition builder's captions resolve through those labels.
COLUMN_DEFS = [
    ("stage", "Stage"),
    ("weeks_in_stage", "Stage Weeks"),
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
    # The TheWrap columns of the 2026-12-19 export, offered only while a stored stock has a value (unused_columns).
    ("wrap_scans", "Wrap Scans"),
    ("wrap_match_count", "Wrap Match Count"),
    ("wrap_extra_scans", "Wrap Extra Scans"),
    ("wrap_extra_count", "Wrap Extra Count"),
    ("wrap_warnings", "Wrap Warnings"),
    ("wrap_warning_count", "Wrap Warning Count"),
    ("wrap_s2_status", "S2 Status"),
    ("stage_weeks", "S2 Weeks"),
    ("wrap_s2_start", "S2 Start"),
    ("wrap_s2_return", "S2 Return %"),
    ("wrap_rs_rank", "Wrap RS Rank"),
    ("wrap_rs_band", "Wrap RS Band"),
    ("wrap_rs_trend", "Wrap RS Trend"),
    ("wrap_sector", "Sector"),
    ("wrap_industry", "Industry"),
    ("wrap_result_date", "Results Date"),
    ("wrap_delivery_pct", "Delivery %"),
    ("wrap_asm", "ASM/ESM/GSM"),
    ("wrap_days_flagged", "Days Flagged"),
    ("wrap_board", "Board"),
]
DEFAULT_VISIBLE_KEYS = ("stage", "stage_mom", "cheat_entry", "pead", "stage_vol",
                        "scans", "scan_count", "strength_scans", "curr_result", "curr_mgmt", "prev_result", "prev_mgmt",
                        "target_avg", "target_median", "target_min", "target_max", "analysts", "target_upside")
# Strength Scans (2026-11-29) is not in the export: it is how many of the row's scans are in the owner's strength
# group (conviction.strength_scan_count), attached by stock_data.apply_view_fields_to_rows, not by apply_stage_to_rows.
DERIVED_KEYS = ("strength_scans",)
# Hidden by default (owner, 2026-12-20; column_layout.py lays out the rest): the five columns another column already
# shows -- a list cell shows its "+N" count, the Stage cell carries the weeks and its hover the Stage 2 run's start.
# Until 2026-12-20 every TheWrap column started hidden.
DEFAULT_HIDDEN_LABELS = {"Wrap Extra Count", "Wrap Warning Count", "Stage Weeks", "S2 Weeks", "S2 Start"}
# The columns added after Stage Vol on 2026-11-29, in display order (a saved column layout gets them once).
EXPORT_COLUMN_KEYS = ("scans", "scan_count", "curr_result", "curr_mgmt", "prev_result", "prev_mgmt")
# The columns added after Prev Mgmt on 2026-12-09, in display order (a saved column layout gets them once).
TARGET_COLUMN_KEYS = ("target_avg", "target_median", "target_min", "target_max", "analysts", "target_upside")
# Shown but not filterable: a list of names that change with the indicator has no fixed value list and no operator
# that fits -- each has a count to filter on, and each Wrap scan is a Yes / No filter of its own ({"type": "wrap_scan"}).
LIST_KEYS = ("scans", "wrap_scans", "wrap_extra_scans", "wrap_warnings")
DISPLAY_ONLY_KEYS = LIST_KEYS
METRIC_LABELS = {label: key for key, label in COLUMN_DEFS if key not in DISPLAY_ONLY_KEYS}


def _stage_label(digit):
    return f"S{digit} {STAGE_NAMES[digit]}" if digit in STAGE_NAMES else "Unknown"


def _clean(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def parse_word(text, vocab):
    """The canonical value of `text` in `vocab` (case-insensitive: the export writes "pending" in lower
    case), or None for a blank or an unknown word -- the caller tells the two apart by whether `text` was
    empty, so a renamed label upstream is reported instead of silently matching nothing."""
    t = _clean(text).lower()
    for value in vocab:
        if t == value.lower():
            return value
    return None


def parse_scans(text, known=()):
    """The scan names of a "Scans" cell as a list, in the order written ("Scan A, Scan B" ->
    ["Scan A", "Scan B"]); a blank cell is an empty list. A comma separates them. Duplicates are dropped.

    `known` are names that may hold a comma themselves (the Wrap scans' own column headers): neighbouring parts that
    together spell one are that one name, spelt as `known` has it, the longest match first. Without it three of the
    export's Wrap scans were each stored as two scans that do not exist (2026-12-26: 61 of 165 rows)."""
    spelt = {re.sub(r"\s*,\s*", ", ", _clean(k)).lower(): _clean(k) for k in known}
    parts = [p for p in (_clean(p) for p in str(text or "").split(",")) if p]
    names, i = [], 0
    while i < len(parts):
        size = next((n for n in range(len(parts) - i, 1, -1) if ", ".join(parts[i:i + n]).lower() in spelt), 1)
        whole = ", ".join(parts[i:i + size])
        name = spelt.get(whole.lower(), whole)
        if name not in names:
            names.append(name)
        i += size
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
    # The TradingView + TheWrap export of 2026-12-19.
    "stockscans_scans", "stockscans_scan_count", "wrap_stage", "wrap_weeks_stage2", "wrap_mom_phase", "wrap_cheat",
    "wrap_pead_drift", "wrap_vol_trend", "wrap_extra_scans", "wrap_extra_count", "wrap_warnings", "wrap_warning_count",
    "wrap_bullish", "wrap_bearish", "wrap_net", "wrap_stage2_status", "wrap_stage2_run_start", "wrap_return_stage2_run",
    "wrap_rs_rank", "wrap_rs_band", "wrap_rs_trend", "wrap_sector", "wrap_industry", "wrap_result_date",
    "wrap_delivery_pct", "wrap_asm_esm_gsm", "wrap_days_flagged", "wrap_board", "wrap_mktcap", "wrap_avg_wkly_value",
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




def parse_stage_digit(text):
    """The wrap_stage cell as a Stage label: "2" -> "S2 Advancing" ("Stage 2" and "S2" read too: the US rows said
    "Stage 2" until the owner standardised them on 2026-12-19). Blank -> None; anything else -> "?" (reported)."""
    t = _clean(text)
    if not t:
        return None
    m = re.fullmatch(r"(?:stage\s*|s)?([1-4])", t, flags=re.IGNORECASE)
    return _stage_label(m.group(1)) if m else "?"


def parse_int(text):
    """A whole-number cell as an int ("1,234" and "-3" read), or None (blank, or not a whole number)."""
    t = _clean(text).replace(",", "")
    return int(t) if re.fullmatch(r"[+-]?\d+", t) else None


def parse_number(text, places=1):
    """A number cell as a float rounded to `places` ("48.36", "+23.8%", "1,234.5" read), or None."""
    t = _clean(text).replace(",", "").rstrip("%").strip()
    if not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", t):
        return None
    return round(float(t), places)


def parse_iso_date(text):
    """A YYYY-MM-DD cell as that string (checked to be a real date), or None."""
    t = _clean(text)
    try:
        return date.fromisoformat(t).isoformat() if re.fullmatch(r"\d{4}-\d{2}-\d{2}", t) else None
    except ValueError:
        return None


_MONTHS = {m: i for i, m in enumerate(("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov",
                                       "dec"), start=1)}


# The window a results date written without a year falls in (together exactly one year, so one year fits).
RESULT_DAYS_AHEAD = 90
RESULT_DAYS_BACK = 365 - RESULT_DAYS_AHEAD


def parse_result_date(text, today=None):
    """The results date as YYYY-MM-DD, or None. The export writes "4 Nov" (Indian rows) or "Nov 12, 2026" (US rows),
    and sometimes an ISO date. A date with no year is read as the latest results (up to RESULT_DAYS_BACK before
    `today`, the upload day) or, failing that, the next ones (up to RESULT_DAYS_AHEAD after it): "4 Nov" and "12 Jun"
    uploaded in December 2026 are this year's, "25 Jan" is next January."""
    t = _clean(text).replace(".", "")
    if not t:
        return None
    iso = parse_iso_date(t)
    if iso:
        return iso
    m = (re.fullmatch(r"(\d{1,2})\s+([A-Za-z]{3,9}),?(?:\s+(\d{4}))?", t)
         or re.fullmatch(r"([A-Za-z]{3,9})\s+(\d{1,2}),?(?:\s+(\d{4}))?", t))
    if not m:
        return None
    a, b, year = m.groups()
    day_s, mon_s = (a, b) if a.isdigit() else (b, a)
    month = _MONTHS.get(mon_s[:3].lower())
    if not month:
        return None
    today = today or datetime.now(timezone.utc).date()
    if year:
        try:
            return date(int(year), month, int(day_s)).isoformat()
        except ValueError:
            return None
    options = []
    for y in (today.year - 1, today.year, today.year + 1):
        try:
            options.append(date(y, month, int(day_s)))
        except ValueError:      # 29 Feb outside a leap year, 31 Apr
            continue
    return next((d.isoformat() for d in options if -RESULT_DAYS_BACK < (d - today).days <= RESULT_DAYS_AHEAD), None)


def parse_pead(text):
    """The post-earnings drift word: one of PEAD_VALUES (case-insensitive; "Mod", "Weak pos" / "Weak neg" read as the
    full words), None for a blank, "None" or "No", else the cell as typed (the caller reports it)."""
    t = _clean(text)
    if t.lower() in _NONE_WORDS or t.lower() == "no":
        return None
    return PEAD_ALIASES.get(t.lower()) or parse_word(t, PEAD_VALUES) or t


_STAGE_CELL = re.compile(r"S([1-4?])\s*-\s*S([1-4?])\s*\(\s*[A-Za-z]+\s+(\d+)\s*P\s*\)", flags=re.IGNORECASE)


def parse_stage_cell(text):
    """{"stage", "stage_prev", "weeks_in_stage"} from the StockScans export's Stage cell, "S3 - S2 (Established 10P)":
    the stage before, the stage now, the weeks in it. None when the cell is not that shape. "S? - S?" is a stock with
    too little history: "Unknown", and no weeks (the "(Mature 0P)" printed beside it describes nothing)."""
    m = _STAGE_CELL.fullmatch(_clean(text))
    if not m:
        return None
    before, now, weeks = m.groups()
    return {"stage": _stage_label(now), "stage_prev": None if before == "?" else _stage_label(before),
            "weeks_in_stage": None if now == "?" else int(weeks)}


def _plain_word(text):
    """A word cell without the arrows the StockScans export draws after it ("Strong \u2191", "Explosive \u2191\u2191")."""
    return _clean(re.sub("[\u2190-\u21ff\ufe0e\ufe0f]", "", str(text or "")))


def parse_momentum(text):
    """The StockScans export's MOM cell as one of STAGE_MOM_VALUES, None for a blank, else the word as typed."""
    t = _plain_word(text)
    if t.lower() in _NONE_WORDS:
        return None
    return MOM_ALIASES.get(t.lower()) or parse_word(t, STAGE_MOM_VALUES) or t


def parse_volume_word(text):
    """The word of an AvgVol cell, without its figure: "281.83Cr Stable" -> "Stable", "12.4B Drying Up" -> "Drying Up".
    None for a blank, else the word as typed when it is not one of STAGE_VOL_VALUES."""
    t = re.sub(r"^\S*\d\S*\s+(?=\S)", "", _plain_word(text))
    return None if t.lower() in _NONE_WORDS else parse_word(t, STAGE_VOL_VALUES) or t


def stage_label(row):
    """The Stage cell's text: the stage and how many weeks the stock has been in it -- "S4 Decline · 12w". The TheWrap
    export counts only a Stage 2 run. A ticker no upload covers is a dash."""
    stage = row.get("stage")
    if not stage:
        return "—"
    weeks = row.get("weeks_in_stage")
    if weeks is None and stage_code(stage) == "S2":
        weeks = row.get("stage_weeks")
    return f"{stage} · {weeks}w" if weeks is not None else stage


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


# (row field, header, vocabulary) of the word columns read with parse_word: a word outside the list is kept as typed
# and reported (the Stage, PEAD and the lists have readers of their own).
_WORD_COLUMNS = (
    ("stage_mom", "wrap_mom_phase", STAGE_MOM_VALUES),
    ("cheat_entry", "wrap_cheat", CE_VALUES),
    ("stage_vol", "wrap_vol_trend", STAGE_VOL_VALUES),
    ("curr_mgmt", "curr mgmt sentiment", MGMT_VALUES),
    ("curr_result", "curr results", RESULT_VALUES),
    ("prev_mgmt", "prev mgmt sentiment", MGMT_VALUES),
    ("prev_result", "prev results", RESULT_VALUES),
    ("wrap_s2_status", "wrap_stage2_status", S2_STATUS_VALUES),
    ("wrap_rs_band", "wrap_rs_band", RS_BAND_VALUES),
    ("wrap_rs_trend", "wrap_rs_trend", RS_TREND_VALUES),
    ("wrap_board", "wrap_board", BOARD_VALUES),
)
# (row field, header, reader) of the number and date columns: a cell that will not read is dropped and reported.
_NUMBER_COLUMNS = (
    ("stage_weeks", "wrap_weeks_stage2", parse_int),
    ("target_avg", "target avg", parse_target_price),
    ("target_median", "target median", parse_target_price),
    ("target_min", "target min", parse_target_price),
    ("target_max", "target max", parse_target_price),
    ("analysts", "analysts", parse_analysts),
    ("target_upside", "target upside %", parse_signed_percent),
    ("wrap_s2_start", "wrap_stage2_run_start", parse_iso_date),
    ("wrap_s2_return", "wrap_return_stage2_run", parse_number),
    ("wrap_rs_rank", "wrap_rs_rank", parse_number),
    ("wrap_delivery_pct", "wrap_delivery_pct", parse_number),
    ("wrap_days_flagged", "wrap_days_flagged", parse_int),
)
# (list field, count field, list header, count header): a list column and the count the export keeps beside it.
_LIST_COLUMNS = (
    ("wrap_extra_scans", "wrap_extra_count", "wrap_extra_scans", "wrap_extra_count"),
    ("wrap_warnings", "wrap_warning_count", "wrap_warnings", "wrap_warning_count"),
)
# Text kept as written (a dash or "none" is no value).
_TEXT_COLUMNS = (("wrap_sector", "wrap_sector"), ("wrap_industry", "wrap_industry"), ("wrap_asm", "wrap_asm_esm_gsm"))

# The StockScans export's own word columns (row field, header, reader); the rest of it is read by the tables above,
# whose headers it shares. Every one of them, as the export spells them, for the preview's "missing or empty" line.
_STOCKSCANS_COLUMNS = (("stage_mom", "MOM", parse_momentum), ("stage_vol", "AvgVol", parse_volume_word),
                       ("cheat_entry", "CE", lambda t: parse_word(t, CE_VALUES) or _text(t)), ("pead", "PEAD", parse_pead))
STOCKSCANS_HEADERS = ("Exchange", "Stage", "MOM", "AvgVol", "CE", "PEAD", "Scans", "Scan Count", "Curr Mgmt Sentiment",
                      "Curr Results", "Prev Mgmt Sentiment", "Prev Results", "Target Avg", "Target Median", "Target Min",
                      "Target Max", "Analysts", "Target Upside %")

# Every column a full TheWrap export carries, by its lower-cased header, for the same line
# (column_notice): the readers' own tables, so a column added to one is covered. A list column is left out of the
# "empty" test -- no stock with a warning is a quiet week, and the count beside it says 0 -- so only its count is.
_LIST_HEADERS = frozenset({"scans", "stockscans_scans", WRAP_LIST_HEADER} | {header for _f, _c, header, _n in _LIST_COLUMNS})
EXPECTED_HEADERS = tuple(dict.fromkeys(
    ["exchange", "wrap_stage", "wrap_pead_drift", "wrap_result_date", "stockscans_scans", "stockscans_scan_count",
     WRAP_LIST_HEADER, WRAP_COUNT_HEADER]
    + [header for _f, header, _r in _WORD_COLUMNS + _NUMBER_COLUMNS]
    + [header for _f, header in _TEXT_COLUMNS]
    + [h for _f, _c, header, count in _LIST_COLUMNS for h in (header, count)]))
# Empty by nature when the file has no such stock: the India-only columns, and the Stage 2 run's. "wrap_days_flagged"
# is filled only for a stock under surveillance, so it is never called empty.
_INDIA_HEADERS = frozenset({"scans", "scan count", "stockscans_scans", "stockscans_scan_count", "wrap_delivery_pct", "wrap_asm_esm_gsm",
                            "wrap_days_flagged", "wrap_board"})
_STAGE_2_HEADERS = frozenset({"wrap_weeks_stage2", "wrap_stage2_run_start", "wrap_return_stage2_run"})
_OLD_SPELLINGS = {"stockscans_scans": "scans", "stockscans_scan_count": "scan count"}


def _column_gaps(names, rows):
    """(missing, empty): the headers its export carries and this file lacks, and those it has with no value in any row,
    spelt as the export spells them. `names` maps a lower-cased header to the file's own spelling."""
    def cells(header):
        return [_clean(r.get(names[header])) for r in rows] if header in names else []

    indian = any(_export_region(c) != "OTHER" for c in cells("exchange"))
    quiet = set() if indian else _INDIA_HEADERS
    spelt = ({h: h if "_" in h else h.title() for h in EXPECTED_HEADERS} if "wrap_stage" in names
             else {h.lower(): h for h in STOCKSCANS_HEADERS})
    missing = [s for h, s in spelt.items() if h not in names and _OLD_SPELLINGS.get(h) not in names and h not in quiet]
    if not rows:
        return missing, []
    quiet = quiet | _LIST_HEADERS | {"wrap_days_flagged"}
    if not any(parse_stage_digit(c) == _stage_label("2") for c in cells("wrap_stage")):
        quiet |= _STAGE_2_HEADERS
    return missing, [names[h] for h in spelt if h in names and h not in quiet and not any(cells(h))]


def column_notice(report):
    """The upload preview's line about columns the file lacks or carries empty, or "" when there are none. Importing
    blanks their stored values for the tickers in the file; the signal counts arrived empty in two uploads
    (2026-12-23) and blanked a shown column with no message (owner, 2026-12-26)."""
    missing, empty = report.get("missing_columns") or [], report.get("empty_columns") or []
    parts = ([f"missing from the file: {', '.join(missing)}"] if missing else []) + (
        [f"in the file but empty on every row: {', '.join(empty)}"] if empty else [])
    if not parts:
        return ""
    return ("Column(s) " + "; ".join(parts) + ". Importing blanks these for the tickers in the file, so check the "
            "export first if you did not mean to drop them.")


def _text(value):
    t = _clean(value)
    return None if t.lower() in _NONE_WORDS else t


def parse_stage_csv(raw, today=None):
    """Parse an uploaded export, either of the two (module docstring).

    Returns (records, report). `records` maps (bare symbol, region) -> the fields of
    ROW_FIELDS (less KEPT_FIELDS for a StockScans export, which has none to give); `report` is {"rows", "has_wrap",
    "bad_stage", "bad_values", "wrap_scan_names", "wrap_mismatch"}: how many data rows the file held, whether it is the
    TheWrap export, how many had a Stage cell that is not a stage (kept, with no Stage), the cells outside their
    known vocabulary or that would not read (keyed by header), the Wrap scans in the file's order, how many rows'
    wrap_combined_scans disagreed with their ticks, and the columns the file lacks or carries empty (column_notice
    words them: "missing_columns", "empty_columns"). `today` dates a results day written without a year.

    Raises ValueError when the file can be neither (no Ticker, or no Stage / wrap_stage column).
    """
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8-sig", errors="replace")
    # A text copy can still carry the byte-order mark Excel writes; left on, it hides the Ticker header.
    raw = raw.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(raw))
    names = {str(h).strip().lower(): h for h in (reader.fieldnames or [])}
    data_rows = list(reader)
    has_wrap_export = "wrap_stage" in names
    if "ticker" not in names or not (has_wrap_export or "stage" in names):
        raise ValueError("This is not the Stage Analysis export: it needs a 'Ticker' and a 'Stage' column. Found: "
                         f"{', '.join(str(h) for h in (reader.fieldnames or [])) or 'no header'}.")

    def cell(row, name):
        key = names.get(name)
        return _clean(row.get(key)) if key else ""

    def bad(header, value):
        report["bad_values"].setdefault(header, set()).add(value)

    # The Wrap scans: the tick columns, the count and the combined list. `wrap_order` is every scan name in the
    # export's order (a tick column's header, then any name only the list carries), stored in the meta by
    # merge_upload so the Filters panel can offer each one.
    wrap_headers = wrap_scan_headers(reader.fieldnames, data_rows) if has_wrap_export else []
    wrap_order = [_clean(h) for h in wrap_headers]
    has_wrap_scans = bool(wrap_headers) or has_wrap_export and (WRAP_COUNT_HEADER in names or WRAP_LIST_HEADER in names)
    canonical = {n.lower(): n for n in wrap_order}

    records, report = {}, {"rows": 0, "has_wrap": has_wrap_export, "bad_stage": 0, "bad_values": {}, "wrap_scan_names": wrap_order,
                           "wrap_mismatch": 0}
    report["missing_columns"], report["empty_columns"] = _column_gaps(names, data_rows)
    for row in data_rows:
        symbol = cell(row, "ticker").upper()
        if not symbol:
            continue
        report["rows"] += 1
        parsed = {"stage": None, "stage_prev": None, "weeks_in_stage": None}
        written = cell(row, "wrap_stage" if has_wrap_export else "stage")
        if has_wrap_export:
            stage = parse_stage_digit(written)
            placed = None if stage == "?" else {"stage": stage}
        else:
            placed = parse_stage_cell(written) if written else {}
        if placed is None:
            report["bad_stage"] += 1
            bad(names["wrap_stage" if has_wrap_export else "stage"], written)
        parsed.update(placed or {})
        for field, header, vocab in _WORD_COLUMNS:
            value = cell(row, header)
            if value.lower() in _NONE_WORDS:
                parsed[field] = None
                continue
            parsed[field] = parse_word(value, vocab)
            if parsed[field] is None:
                # Owner, 2026-11-29: a word outside the list is kept as typed (shown uncoloured) and named in
                # the preview, never dropped: a renamed label upstream stays visible instead of vanishing.
                parsed[field] = value
                bad(header, value)
        pead = cell(row, "wrap_pead_drift")
        parsed["pead"] = parse_pead(pead)
        if parsed["pead"] is not None and parsed["pead"] not in PEAD_VALUES:
            bad("wrap_pead_drift", pead)
        # The StockScans scans (India only: a US row has no count, which stays blank, never 0). The header was
        # "Scans" / "Scan Count" in the earlier export; either spelling is read.
        scans = parse_scans(cell(row, "stockscans_scans") or cell(row, "scans"))
        parsed["scans"] = scans or None
        parsed["scan_count"] = parse_scan_count(cell(row, "stockscans_scan_count") or cell(row, "scan count"), scans)
        for field, header, read in _NUMBER_COLUMNS:
            value = cell(row, header)
            parsed[field] = read(value) if value.lower() not in _NONE_WORDS else None
            if value.lower() not in _NONE_WORDS and parsed[field] is None:
                bad(header, value)
        result_day = cell(row, "wrap_result_date")
        parsed["wrap_result_date"] = parse_result_date(result_day, today)
        if result_day and parsed["wrap_result_date"] is None:
            bad("wrap_result_date", result_day)
        for field, header in _TEXT_COLUMNS:
            parsed[field] = _text(cell(row, header))
        # A list and its count: a row the export lists with an empty list and a count of 0 was checked and has none;
        # a count that is not a whole number falls back to the list's length.
        for field, count_field, header, count_header in _LIST_COLUMNS:
            if header not in names and count_header not in names:
                parsed[field] = parsed[count_field] = None
                continue
            items = parse_scans(cell(row, header))
            count = parse_int(cell(row, count_header))
            parsed[field] = items
            parsed[count_field] = count if count is not None else len(items)
        # The Wrap scans: the combined list first, a ticked name it lacks after it, each name spelt as its column
        # header. A row whose list and ticks disagree is counted for the preview (they agreed on every row of the
        # first export). No Wrap columns in the file: both fields stay None, not [] / 0.
        if has_wrap_scans:
            listed = parse_scans(cell(row, WRAP_LIST_HEADER), known=wrap_order)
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
        if not has_wrap_export:
            for field, header, read in _STOCKSCANS_COLUMNS:
                value = cell(row, header.lower())
                parsed[field] = read(value)
                if parsed[field] is not None and parsed[field] not in CATEGORICAL_FIELDS[field]:
                    bad(names[header.lower()], value)
            for field in KEPT_FIELDS:
                del parsed[field]
        records[(symbol, _export_region(cell(row, "exchange")))] = parsed
    report["bad_values"] = {k: sorted(v) for k, v in report["bad_values"].items()}
    return records, report


def match_to_universe(records, universe):
    """Pair parsed records with the tickers the watchlists hold.

    Returns ({ticker: fields}, unmatched, missing): `unmatched` are the export's
    symbols no watchlist holds, `missing` the watchlist tickers the export lacks.
    A row that is the other Indian listing of a held stock is neither: listing_notices words it.
    """
    by_key = _by_region(universe)
    matched = {}
    for key, fields in records.items():
        ticker = by_key.get(key)
        if ticker:
            matched[ticker] = dict(fields)
    other = {key for key, _held in _other_listings(records, by_key)}
    unmatched = sorted(key[0] for key in records if key not in by_key and key not in other)
    missing = sorted(t for k, t in by_key.items() if t not in matched)
    return matched, unmatched, missing


def _by_region(universe):
    out = {}
    for ticker in universe:
        out.setdefault(ticker_region(ticker), ticker)
    return out


def _other_listings(records, by_key):
    """[((symbol, region), held ticker)] for the rows whose own listing no watchlist holds while the same symbol is
    held on the other Indian exchange."""
    swap = {"NSE": "BSE", "BSE": "NSE"}
    return [((sym, region), by_key[(sym, swap[region])]) for (sym, region) in records
            if region in swap and (sym, region) not in by_key and (sym, swap[region]) in by_key]


def listing_notices(records, universe):
    """(caption, warning) for the upload preview about a stock the file lists under the exchange you do not hold it on;
    "" for either when there is none. The caption: the held listing has its own row, so this one is skipped (owner,
    2026-12-27: a stock the export lists under both exchanges was reported as "on none of your watchlists" although
    its held listing had just been read). The warning: the held listing has no row, so it is not updated."""
    skipped, not_updated = [], []
    for (sym, region), held in _other_listings(records, _by_region(universe)):
        if ticker_region(held) in records:
            skipped.append(f"{sym} ({region}): you hold {held}, which has its own row")
        else:
            not_updated.append(f"{held}: the file has {sym} only as its {region} listing")
    caption = f"Second listing(s) skipped: {'; '.join(sorted(skipped))}." if skipped else ""
    warning = (f"Not updated -- {'; '.join(sorted(not_updated))}. Export the listing you hold, or hold the one in the "
               "file.") if not_updated else ""
    return caption, warning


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


def merge_upload(existing, matched, filename="", now=None, wrap_names=None, clear_wrap=False):
    """The file's contents after an upload: every matched ticker replaced, every other
    one kept as it was. Merged rather than replaced so a CSV exported from ONE
    watchlist does not blank the rest; each entry carries the date it was uploaded, so
    an old one is visible as old. `wrap_names` (parse_stage_csv's report["wrap_scan_names"]) becomes the meta's
    list of Wrap scans; a TheWrap upload without them keeps the previous list.

    `clear_wrap` (a StockScans import: not report["has_wrap"]) empties what only the TheWrap export fills, for the stocks
    NOT in the file too, and drops the scan names: those values would otherwise never change again and keep counting in
    Sentiment (owner, 2027-01-01). A field the file has no column for and that hardly changes (KEPT_FIELDS) is carried
    over from the stored entry."""
    now = now or datetime.now(timezone.utc)
    stamp = now.strftime("%Y-%m-%d")
    tickers = dict(existing.get("tickers") or {})
    if clear_wrap:
        gone = set(WRAP_FIELDS) - set(KEPT_FIELDS)
        tickers = {t: {f: v for f, v in (entry or {}).items() if f not in gone} for t, entry in tickers.items()}
    for ticker, fields in matched.items():
        before = tickers.get(ticker) or {}
        carried = {f: before[f] for f in KEPT_FIELDS if f not in fields and before.get(f) is not None}
        tickers[ticker] = {**fields, **carried, "uploaded": stamp}
    meta = {"uploaded_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "source": _clean(filename)[:120],
            "tickers_updated": len(matched)}
    kept = list(wrap_names) if wrap_names else list((existing.get("meta") or {}).get("wrap_scan_names") or [])
    if kept and not clear_wrap:
        meta["wrap_scan_names"] = kept
    return {"meta": meta, "tickers": tickers}


def unused_columns(data):
    """The COLUMN_DEFS keys only one of the two exports fills (WRAP_FIELDS, weeks_in_stage) that no stored stock has a
    value for: the app leaves them out of the table, the column picker, the sort and the Filters menu, and they come
    back with the next upload that fills them. An empty list or a 0 is a value (checked, none found)."""
    filled = {f for entry in ((data or {}).get("tickers") or {}).values() for f, v in (entry or {}).items() if v is not None}
    return {k for k, _label in COLUMN_DEFS if (k in WRAP_FIELDS or k == "weeks_in_stage") and k not in filled}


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
