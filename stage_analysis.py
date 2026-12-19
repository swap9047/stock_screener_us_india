"""
Stage Analysis: the sidebar CSV upload and the columns it feeds.

The indicators run outside this app; their combined screener export (TradingView + TheWrap, owner 2026-12-19) is
uploaded here and stored per ticker in stage_analysis.json. Every value is read off the latest FULL CLOSED week (the
indicators are weekly), so it only changes once a week: upload after a week closes. Nothing is computed -- the file is
the source, so every value is exactly what the indicator showed (Target Upside % aside, below).

Only this export is read (owner, 2026-12-19: "drop current upload logic"). The earlier export -- a "Stage" cell like
"S1 - S2 (Developing 8P)", MOM, AvgVol, CE, PEAD -- is refused with a message: it carried a previous stage and a
confidence this one has not, and words (Stage Mom "Strong", PEAD "Mod") the new lists do not hold. A file is this
export when it has a Ticker and a wrap_stage column. Columns read (header -> row field):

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
  wrap_bullish, wrap_bearish, wrap_net wrap_bullish, wrap_bearish, wrap_net   the indicator's signal counts
  wrap_stage2_status, wrap_stage2_run_start, wrap_return_stage2_run
                                       wrap_s2_status, wrap_s2_start, wrap_s2_return   the Stage 2 run
  wrap_rs_rank, wrap_rs_band, wrap_rs_trend   wrap_rs_rank, wrap_rs_band, wrap_rs_trend   the export's RS percentile
                                       (0-100) and its words; the screener's own RS columns are separate
  wrap_sector, wrap_industry           wrap_sector, wrap_industry
  wrap_result_date                     wrap_result_date   "4 Nov" or "Nov 12, 2026", stored as YYYY-MM-DD
  wrap_delivery_pct, wrap_asm_esm_gsm, wrap_days_flagged, wrap_board   (India only)

Not read, on purpose: Watchlists, Fast, Med, Slow, Beta (the screener computes its own), wrap_mktcap (a bare number
with no unit: crores for India, $ billions for the US) and wrap_avg_wkly_value.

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
CE_VALUES = ["Yes", "No"]
# Post-earnings drift (wrap_pead_drift), best-first: the signed words strongest-up to strongest-down, the unsigned
# ones (the export does not say which way) in the middle, strongest first.
PEAD_VALUES = ["Strong positive", "Moderate positive", "Weak positive", "Strong", "Moderate", "Weak",
               "Weak negative", "Moderate negative", "Strong negative"]
# The spellings the export used before it wrote them out (2026-12-18 files): read as the full words.
PEAD_ALIASES = {"weak pos": "Weak positive", "weak neg": "Weak negative", "mod pos": "Moderate positive",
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
ROW_FIELDS = ("stage", "stage_weeks", "stage_mom", "cheat_entry", "pead", "stage_vol",
              "scans", "scan_count", "curr_result", "curr_mgmt", "prev_result", "prev_mgmt",
              "target_avg", "target_median", "target_min", "target_max", "analysts", "target_upside",
              "wrap_scans", "wrap_match_count", "wrap_extra_scans", "wrap_extra_count",
              "wrap_warnings", "wrap_warning_count", "wrap_bullish", "wrap_bearish", "wrap_net",
              "wrap_s2_status", "wrap_s2_start", "wrap_s2_return", "wrap_rs_rank", "wrap_rs_band", "wrap_rs_trend",
              "wrap_sector", "wrap_industry", "wrap_result_date", "wrap_delivery_pct", "wrap_asm",
              "wrap_days_flagged", "wrap_board")

# (row field, column label) in display order. ONE list, so the table's column
# registry (app.build_column_defs) and the filter registry
# (stock_data.get_filterable_metrics) cannot spell a label differently -- the glossary
# and the condition builder's captions resolve through those labels.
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
    # The TheWrap columns of the 2026-12-19 export, offered hidden until the owner picks what to show (owner,
    # 2026-12-19: "we will discuss column visibility and order later").
    ("wrap_scans", "Wrap Scans"),
    ("wrap_match_count", "Wrap Match Count"),
    ("wrap_extra_scans", "Wrap Extra Scans"),
    ("wrap_extra_count", "Wrap Extra Count"),
    ("wrap_warnings", "Wrap Warnings"),
    ("wrap_warning_count", "Wrap Warning Count"),
    ("wrap_bullish", "Wrap Bullish"),
    ("wrap_bearish", "Wrap Bearish"),
    ("wrap_net", "Wrap Net"),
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
# Hidden by default (owner, 2026-12-20; column_layout.py lays out the rest): the six columns another column already
# shows -- Wrap Net's hover splits it into Bullish / Bearish, a list cell shows its "+N" count, the Stage cell carries
# the Stage 2 run's weeks and its hover the start. Until 2026-12-20 every TheWrap column started hidden.
DEFAULT_HIDDEN_LABELS = {"Wrap Bullish", "Wrap Bearish", "Wrap Extra Count", "Wrap Warning Count", "S2 Weeks",
                         "S2 Start"}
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
    """The post-earnings drift word: one of PEAD_VALUES (case-insensitive; "Weak pos" / "Weak neg" read as the full
    words), None for a blank or "None", else the cell as typed (the caller reports it)."""
    t = _clean(text)
    if t.lower() in _NONE_WORDS:
        return None
    return PEAD_ALIASES.get(t.lower()) or parse_word(t, PEAD_VALUES) or t


def stage_label(row):
    """The Stage cell's text: the stage, and for a Stage 2 run how many weeks it has lasted --
    "S2 Advancing · 14w". A ticker no upload covers is a dash."""
    stage = row.get("stage")
    if not stage:
        return "—"
    weeks = row.get("stage_weeks")
    return f"{stage} · {weeks}w" if weeks is not None and stage_code(stage) == "S2" else stage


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


# The headers a file must carry to be this export (lower-cased).
REQUIRED_HEADERS = ("ticker", "wrap_stage")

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
    ("wrap_bullish", "wrap_bullish", parse_int),
    ("wrap_bearish", "wrap_bearish", parse_int),
    ("wrap_net", "wrap_net", parse_int),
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


def _text(value):
    t = _clean(value)
    return None if t.lower() in _NONE_WORDS else t


def parse_stage_csv(raw, today=None):
    """Parse an uploaded export.

    Returns (records, report). `records` maps (bare symbol, region) -> the fields of
    ROW_FIELDS; `report` is {"rows", "bad_stage", "bad_values", "wrap_scan_names", "wrap_mismatch"}: how many data
    rows the file held, how many had a wrap_stage cell that is not 1-4 (kept, with no Stage), the cells outside their
    known vocabulary or that would not read (keyed by header), the Wrap scans in the file's order, and how many rows'
    wrap_combined_scans disagreed with their ticks. `today` dates a results day written without a year.

    Raises ValueError when the file cannot be this export (no Ticker or wrap_stage column) -- the earlier export,
    with its "S1 - S2 (Developing 8P)" Stage cell, included.
    """
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8-sig", errors="replace")
    # A text copy can still carry the byte-order mark Excel writes; left on, it hides the Ticker header.
    raw = raw.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(raw))
    names = {str(h).strip().lower(): h for h in (reader.fieldnames or [])}
    data_rows = list(reader)
    if any(h not in names for h in REQUIRED_HEADERS):
        old = "stage" in names and "ticker" in names
        raise ValueError(
            ("This is the earlier Stage Analysis export, which is no longer read: upload the TradingView + TheWrap "
             "export (it has a 'wrap_stage' column)." if old else
             "This is not the TradingView + TheWrap export: it needs a 'Ticker' and a 'wrap_stage' column.")
            + f" Found: {', '.join(str(h) for h in (reader.fieldnames or [])) or 'no header'}."
        )

    def cell(row, name):
        key = names.get(name)
        return _clean(row.get(key)) if key else ""

    def bad(header, value):
        report["bad_values"].setdefault(header, set()).add(value)

    # The Wrap scans: the tick columns, the count and the combined list. `wrap_order` is every scan name in the
    # export's order (a tick column's header, then any name only the list carries), stored in the meta by
    # merge_upload so the Filters panel can offer each one.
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
        parsed = {}
        stage = parse_stage_digit(cell(row, "wrap_stage"))
        if stage == "?":
            report["bad_stage"] += 1
            bad("wrap_stage", cell(row, "wrap_stage"))
            stage = None
        parsed["stage"] = stage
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
