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
(the last six since the 2026-12-08 export). Five of the first set and all of the second and third become
columns (plus three parts of the Stage cell, offered hidden):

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

The combined export (owner, 2026-12-19: "Full_combined_file.csv") adds the weekly wrap-up's columns
(`wrap_*`), eleven tick columns, one per wrap scan ("Quiet accumulation" ... "✓" or blank), and drops CE and
PEAD. Every column the screener did not already keep is stored too (EXPORT_EXTRA_SPEC below), shown and
filterable, and published in the stage group; CE and PEAD fall back to wrap_cheat / wrap_pead_drift when the
export has no CE / PEAD cell. The screener's own computed fields are never overwritten: where the export
repeats one (its RS, price, 1M / 3M return, market cap) it is kept under its own "(Export)" label.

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

# --- The combined export's extra columns (owner, 2026-12-19) ---------------------------------------------------
# Vocabularies of the extra word columns, best-first like every categorical (AGENTS.md, "Sorting"), the words as the
# 2026-12-19 export writes them. A word outside its list is kept as typed and named in the upload preview, as the
# Curr / Prev columns are. Beta's bands are not quality-ranked: Low first (the calmest), Inverse last.
RS_BAND_VALUES = ["Strong", "Weak"]
BETA_BAND_VALUES = ["Low", "Medium", "High", "Inverse"]
WRAP_STAGE2_STATUS_VALUES = ["Continues trend", "Resumed", "Re-entry", "Removed"]
WRAP_RS_TREND_VALUES = ["Sustained rise", "Rising", "Falling", "Sustained fall"]
WRAP_VOL_TREND_VALUES = ["Explosive", "Rising", "Stable", "Declining", "Drying up"]
WRAP_RS_BAND_VALUES = ["Elite", "Strong", "Above average", "Below average", "Weak", "Very weak"]
WRAP_MOM_PHASE_VALUES = ["Accelerating", "Recovering", "Losing momentum", "Declining"]
WRAP_BOARD_VALUES = ["Main board", "SME"]
YES_NO_VALUES = ["Yes", "No"]

# The eleven wrap-scan tick columns, as the export names them ("✓" when the stock matched that scan).
WRAP_SCAN_COLUMNS = (
    ("wrap_cheat_entry_scan", "Early entry inside a base (cheat entry)"),
    ("wrap_new_stage2", "New Stage 2"),
    ("wrap_pullback_40w", "Pullback to 40-week average in Stage 2"),
    ("wrap_new_52w_high", "New 52-week high today"),
    ("wrap_smart_money_breakout", "Smart money + breakout"),
    ("wrap_quality_fair_price", "Quality at fair price"),
    ("wrap_turnaround_breakout", "Turnaround breaking out"),
    ("wrap_quiet_accumulation", "Quiet accumulation"),
    ("wrap_under_owned_growers", "Under-owned growers"),
    ("wrap_order_book_leaders", "Order book leaders"),
    ("wrap_pullback_50d", "Pullback to 50-day average in uptrend"),
)

# (row field, column label, export column (lower case), kind, vocabulary, unit, description) -- ONE list for the
# parser, the table's columns, the filters, the glossary and the published stage group (market_api), so a field
# cannot be parsed and then forgotten somewhere. Kinds:
#   pct     "+4.4%" -> 4.4               num    a plain number          int    a whole number
#   text    as written ("—" = blank)       list   "A, B" -> ["A", "B"] (display-only)
#   flag    "✓" -> "Yes", blank -> "No"     word   one of `vocab`, else kept as typed and reported
#   stage   "2" / "Stage 2" -> "S2"      rs     "+17.0% Strong" -> the number; the word is rs_band
#   beta    "0.81 Medium" -> 0.81; the word is beta_band
#   money   "948.54Cr" / "331.37M" -> a plain amount (rupees or dollars), as market_cap is published
#   band    the word part of an rs / beta cell (parsed with it, so its column is the same)
# Units are market_api's ("price", "money", "%", "x", "").
EXPORT_EXTRA_SPEC = [
    # The indicator's own columns the stage upload used to skip.
    ("export_rs", "RS (Export)", "rs", "rs", None, "%",
     "The indicator's weekly relative strength vs its benchmark. Stored, not shown: RS-W displays it (REPLACED_KEYS)."),
    ("export_rs_band", "RS Band (Export)", "rs", "band", RS_BAND_VALUES, "",
     "The indicator's word for that relative strength: Strong or Weak."),
    ("export_fast", "Fast %", "fast", "pct", None, "%",
     "How far the fast weekly EMA (10W) sits from the price: EMA / close - 1, in percent, so a NEGATIVE figure means the "
     "price is ABOVE the EMA. As exported; for a stock the export does not cover, worked out from the screener's own "
     "weekly EMA."),
    ("export_med", "Med %", "med", "pct", None, "%",
     "How far the medium weekly EMA (20W) sits from the price: EMA / close - 1, in percent (negative = price above it). "
     "As exported; else worked out from the screener's own weekly EMA."),
    ("export_slow", "Slow %", "slow", "pct", None, "%",
     "How far the slow weekly EMA (40W) sits from the price: EMA / close - 1, in percent (negative = price above it). "
     "As exported; else worked out from the screener's own weekly EMA."),
    ("beta", "Beta", "beta", "beta", None, "x", "The stock's beta, as exported (below 0 moves against the market)."),
    ("beta_band", "Beta Band", "beta", "band", BETA_BAND_VALUES, "", "The export's word for that beta: Low, Medium, High or Inverse."),
    ("avg_vol_value", "AvgVol Value", "avgvol", "money", None, "money",
     "The figure of the export's AvgVol cell (its average traded value) as a plain amount in the stock's own currency (rupees or dollars, not crore or millions). Stage Vol keeps the word."),
    # The weekly wrap-up's scan matches.
    *[(field, label, label.lower(), "flag", YES_NO_VALUES, "", f"Yes when the stock matched the weekly wrap-up's '{label}' scan this week.")
      for field, label in WRAP_SCAN_COLUMNS],
    ("wrap_match_count", "Wrap Match Count", "wrap match count", "int", None, "", "How many of the eleven wrap scans the stock matched."),
    ("wrap_combined_scans", "Wrap Scans", "wrap_combined_scans", "list", None, "", "The names of the wrap scans it matched."),
    ("wrap_bullish", "Wrap Bullish", "wrap_bullish", "int", None, "", "The wrap-up's count of bullish signals."),
    ("wrap_bearish", "Wrap Bearish", "wrap_bearish", "int", None, "", "The wrap-up's count of bearish signals."),
    ("wrap_net", "Wrap Net", "wrap_net", "int", None, "", "Bullish minus bearish signals."),
    ("wrap_stage", "Wrap Stage", "wrap_stage", "stage", STAGE_CODES, "", "The wrap-up's own stage, S1-S4 (it can differ from the indicator's Stage)."),
    ("wrap_stage2_status", "Stage 2 Status", "wrap_stage2_status", "word", WRAP_STAGE2_STATUS_VALUES, "",
     "Where the stock is in Stage 2: Continues trend, Resumed, Re-entry or Removed (blank when not in Stage 2)."),
    ("wrap_weeks_stage2", "Weeks in Stage 2", "wrap_weeks_stage2", "int", None, "", "Weeks in the current Stage 2 run, by the wrap-up's count."),
    ("wrap_rs_rank", "RS Rank", "wrap_rs_rank", "num", None, "", "Relative-strength rank, 0-100 (100 = strongest)."),
    ("wrap_mom_rank", "Mom Rank", "wrap_mom_rank", "num", None, "", "Momentum rank, 0-100 (100 = strongest)."),
    ("wrap_rs_trend", "RS Trend", "wrap_rs_trend", "word", WRAP_RS_TREND_VALUES, "", "Direction of relative strength: Sustained rise, Rising, Falling or Sustained fall."),
    ("wrap_cheat", "Wrap Cheat Entry", "wrap_cheat", "word", YES_NO_VALUES, "",
     "Cheat entry: Yes or No, from the wrap-up (it replaced the CE column). An upload without the wrap-up shows the "
     "export's own CE here."),
    ("wrap_vol_trend", "Wrap Vol Trend", "wrap_vol_trend", "word", WRAP_VOL_TREND_VALUES, "", "The wrap-up's volume trend: Explosive, Rising, Stable, Declining or Drying up."),
    ("wrap_pead_drift", "PEAD Drift", "wrap_pead_drift", "text", None, "",
     "Post-earnings announcement drift WITH its direction (Strong positive, Moderate negative, Weak neg, None): it "
     "replaced the PEAD column, which kept only the strength, so a strong negative drift read 'Strong'. An upload "
     "without the wrap-up shows the export's own PEAD word here."),
    ("wrap_result_date", "Result Date", "wrap_result_date", "text", None, "", "The latest results date, as exported (day and month)."),
    ("wrap_delivery_pct", "Delivery %", "wrap_delivery_pct", "num", None, "%", "Share of traded volume taken as delivery (Indian stocks)."),
    ("wrap_extra_scans", "Extra Scans", "wrap_extra_scans", "list", None, "", "Other wrap-up screens the stock passed (e.g. fund buying, top by RS)."),
    ("wrap_extra_count", "Extra Scan Count", "wrap_extra_count", "int", None, "", "How many of those extra screens it passed."),
    ("wrap_warnings", "Warnings", "wrap_warnings", "list", None, "", "The wrap-up's warnings (distribution, entered Stage 3 / 4, guidance cut ...)."),
    ("wrap_warning_count", "Warning Count", "wrap_warning_count", "int", None, "", "How many warnings."),
    ("wrap_sector", "Sector", "wrap_sector", "text", None, "", "Sector, as the export classes it."),
    ("wrap_industry", "Industry", "wrap_industry", "text", None, "", "Industry, as the export classes it."),
    ("wrap_rs_band", "RS Band", "wrap_rs_band", "word", WRAP_RS_BAND_VALUES, "", "The wrap-up's RS band: Elite, Strong, Above average, Below average, Weak or Very weak."),
    ("wrap_mom_phase", "Mom Phase", "wrap_mom_phase", "word", WRAP_MOM_PHASE_VALUES, "", "Momentum phase: Accelerating, Recovering, Losing momentum or Declining."),
    ("wrap_avg_wkly_value", "Avg Wkly Value", "wrap_avg_wkly_value", "num", None, "",
     "Average weekly traded value, as exported: rupee crore for an Indian stock, dollar millions for a US one."),
    ("wrap_stage2_run_start", "Stage 2 Run Start", "wrap_stage2_run_start", "text", None, "", "When the current Stage 2 run began (YYYY-MM-DD)."),
    ("wrap_return_stage2_run", "Stage 2 Run Return %", "wrap_return_stage2_run", "num", None, "%", "Return since the Stage 2 run began."),
    ("wrap_mktcap", "Mkt Cap (Export)", "wrap_mktcap", "num", None, "",
     "Market cap as exported: rupee crore for an Indian stock, dollar billions for a US one. The screener's Market Cap stays as computed."),
    ("wrap_asm_esm_gsm", "Surveillance", "wrap_asm_esm_gsm", "text", None, "", "The exchange's surveillance measure (ASM / ESM / GSM and its stage), blank when none."),
    ("wrap_days_flagged", "Days Flagged", "wrap_days_flagged", "int", None, "", "Days under that surveillance measure."),
    ("wrap_board", "Board", "wrap_board", "word", WRAP_BOARD_VALUES, "", "Main board or SME."),
    ("wrap_price", "Price (Export)", "wrap_price", "num", None, "price", "Price as exported (filled for some rows only). The screener's Last Close stays as computed."),
    ("wrap_return_1m", "Return 1M % (Export)", "wrap_return_1m", "num", None, "%", "1-month return as exported. The screener's Perf 1M % stays as computed."),
    ("wrap_return_3m", "Return 3M % (Export)", "wrap_return_3m", "num", None, "%", "3-month return as exported. The screener's Perf 3M % stays as computed."),
    ("wrap_raw_rs", "Raw RS", "wrap_raw_rs", "num", None, "", "The wrap-up's raw relative-strength figure (filled for some rows only)."),
    ("wrap_raw_mom_7w", "Raw Mom 7W", "wrap_raw_mom_7w", "num", None, "", "The wrap-up's raw 7-week momentum figure (filled for some rows only)."),
    ("wrap_current_streak", "Current Streak", "wrap_current_streak", "int", None, "", "The wrap-up's current streak, in weeks (filled for some rows only)."),
    ("wrap_pct_per_wk", "% per Week", "wrap_pct_per_wk", "num", None, "%", "Average percent gained per week (filled for some rows only)."),
]
EXTRA_KEYS = tuple(field for field, *_ in EXPORT_EXTRA_SPEC)
# Duplicates, the export's version kept (owner, 2026-12-19: "in case of duplicates keep wrap or export version, drop the
# screener calculated version"). Stored with the upload but not shown or published under their own name:
#   export_rs   -- the screener's RS-W column and the published rs_weekly SHOW it (shown_rs_weekly), the computed RS-W
#                  standing in where the export has none; Trend, Conviction and alert rules keep the computed value
#                  (owner: display and Claude chat only). On the 12-19 file the median gap was 0.1, 11 of 149 over 0.5 (largest 5.3).
#   cheat_entry -- Wrap Cheat Entry is the column (the combined export's CE was copied from it anyway);
#   pead        -- PEAD Drift is the column: PEAD dropped the direction (4 "Strong" were Strong negative on 12-19).
# Fast / Med / Slow % stay and stand in for the EMA distance; the screener's EMA levels stay (TA Rules reads them).
# fill_export_fallbacks puts the screener's own value in each kept column a stock's upload lacks.
REPLACED_KEYS = ("export_rs", "cheat_entry", "pead")
SHOWN_EXTRA_SPEC = [spec for spec in EXPORT_EXTRA_SPEC if spec[0] not in REPLACED_KEYS]
SHOWN_EXTRA_KEYS = tuple(field for field, *_ in SHOWN_EXTRA_SPEC)
# List fields are shown as text and are not filterable (no fixed value set), like Scans; the count beside each is.
EXTRA_LIST_KEYS = tuple(field for field, _l, _c, kind, *_ in EXPORT_EXTRA_SPEC if kind == "list")
# Free-text fields, for filters.TEXT_METRICS (kept out of Metric B; typed values match as text).
EXTRA_TEXT_KEYS = tuple(field for field, _l, _c, kind, *_ in EXPORT_EXTRA_SPEC if kind == "text")
# Word fields with a fixed value set, for filters.CATEGORICAL_METRICS (a dropdown, rank-sorted).
EXTRA_CATEGORICAL_FIELDS = {field: list(vocab) for field, _l, _c, kind, vocab, *_ in EXPORT_EXTRA_SPEC
                            if kind in ("word", "flag", "band", "stage") and vocab}
# CE / PEAD from the wrap-up when the export has no CE / PEAD cell (the combined export dropped both). wrap_pead_drift
# carries a direction ("Strong positive", "Weak neg"); PEAD keeps the strength, PEAD Drift the whole word.
_PEAD_FROM_DRIFT = (("strong", "Strong"), ("moderate", "Mod"), ("mod", "Mod"), ("weak", "Weak"), ("none", "No"), ("no", "No"))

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
    # The combined export's word columns (2026-12-19).
    **EXTRA_CATEGORICAL_FIELDS,
}

# The fields a stored ticker entry carries, in the order they are attached to rows.
ROW_FIELDS = ("stage", "stage_prev", "stage_conf", "stage_weeks", "stage_mom", "cheat_entry", "pead", "stage_vol",
              "scans", "scan_count", "curr_result", "curr_mgmt", "prev_result", "prev_mgmt",
              "target_avg", "target_median", "target_min", "target_max", "analysts", "target_upside") + EXTRA_KEYS

# (row field, column label) in display order. ONE list, so the table's column
# registry (app.build_column_defs) and the filter registry
# (stock_data.get_filterable_metrics) cannot spell a label differently -- the glossary
# and the condition builder's captions resolve through those labels. The first four
# show by default, right after Sentiment; the other three are the parts of the Stage
# cell, offered hidden.
COLUMN_DEFS = [
    ("stage", "Stage"),
    ("stage_mom", "Stage Mom"),
    # CE and PEAD were here until 2026-12-19; Wrap Cheat Entry and PEAD Drift replaced them (REPLACED_KEYS).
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
    # The combined export's extra columns (owner, 2026-12-19: shown, all of them), right after Target Upside %.
    *[(field, label) for field, label, *_ in SHOWN_EXTRA_SPEC],
    ("stage_prev", "Prev Stage"),
    ("stage_conf", "Stage Conf"),
    ("stage_weeks", "Stage Weeks"),
]
DEFAULT_VISIBLE_KEYS = ("stage", "stage_mom", "stage_vol",
                        "scans", "scan_count", "strength_scans", "curr_result", "curr_mgmt", "prev_result", "prev_mgmt",
                        "target_avg", "target_median", "target_min", "target_max", "analysts", "target_upside") + SHOWN_EXTRA_KEYS
# Strength Scans (2026-11-29) is not in the export: it is how many of the row's scans are in the owner's strength
# group (conviction.strength_scan_count), attached by stock_data.apply_view_fields_to_rows, not by apply_stage_to_rows.
DERIVED_KEYS = ("strength_scans",)
DEFAULT_HIDDEN_LABELS = {"Prev Stage", "Stage Conf", "Stage Weeks"}
# The columns added after Stage Vol on 2026-11-29, in display order (a saved column layout gets them once).
EXPORT_COLUMN_KEYS = ("scans", "scan_count", "curr_result", "curr_mgmt", "prev_result", "prev_mgmt")
# The columns added after Prev Mgmt on 2026-12-09, in display order (a saved column layout gets them once).
TARGET_COLUMN_KEYS = ("target_avg", "target_median", "target_min", "target_max", "analysts", "target_upside")
# The combined export's columns, added after Target Upside % on 2026-12-19 (a saved column layout gets them once).
EXTRA_COLUMN_KEYS = SHOWN_EXTRA_KEYS
# Shown but not filterable: Scans is a list of names, 35 of them today and changing with the indicator, so
# there is no fixed value list to pick from and no operator that fits (Scan Count is the number to filter on).
DISPLAY_ONLY_KEYS = ("scans",) + EXTRA_LIST_KEYS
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


def _blank_dash(text):
    """The cell's text, or "" for a blank, the export's dash ("\u2014", "-") or a NaN ("NaN", "NaN%": the 2026-12-19
    export prints one in Slow for a stock with too little history). "None" is a word here (PEAD Drift's "no drift"),
    not a blank."""
    t = _clean(text)
    return "" if t in ("\u2014", "-", "\u2013") or t.lower().rstrip("%") == "nan" else t


def parse_number(text):
    """A plain number cell as a float, or None: "48.36" -> 48.36, "1,073.9" -> 1073.9; blank, a dash or a word ->
    None. Never inf or nan."""
    t = _blank_dash(text).replace(",", "")
    if not re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", t):
        return None
    return _finite(t)


def parse_int(text):
    """A whole-number cell as an int ("14", "14.0"), or None."""
    number = parse_number(text)
    return int(number) if number is not None and float(number).is_integer() else None


def parse_number_word(text):
    """(number, word) of a cell like "+17.0% Strong" or "0.81 Medium" or "-0.09 Inverse"; either may be None."""
    m = re.match(r"^\s*([+-]?\d+(?:\.\d+)?)\s*%?\s*(.*)$", _clean(text))
    if not m:
        word = _clean(text)
        return None, (word or None)
    return _finite(m.group(1)), (_clean(m.group(2)) or None)


_MONEY_UNITS = {"": 1.0, "K": 1e3, "L": 1e5, "M": 1e6, "CR": 1e7, "B": 1e9}


def parse_money_figure(text):
    """The figure of an AvgVol cell as a plain amount: "948.54Cr Rising" -> 9_485_400_000.0, "331.37M Stable" ->
    331_370_000.0, "1.2B" -> 1.2e9; None when the leading token is not a number with a known unit."""
    head = _clean(text).split(" ")[0] if _clean(text) else ""
    m = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)([A-Za-z]*)", head.replace(",", ""))
    if not m or m.group(2).upper() not in _MONEY_UNITS:
        return None
    return _finite(float(m.group(1)) * _MONEY_UNITS[m.group(2).upper()])


def parse_wrap_stage(text):
    """"2" / "Stage 2" / "S2" -> "S2"; anything else None."""
    m = re.fullmatch(r"(?:stage\s*|s)?([1-4])", _blank_dash(text).lower())
    return f"S{m.group(1)}" if m else None


def pead_from_drift(text):
    """PEAD's word from the wrap-up's drift ("Strong positive" -> "Strong", "Moderate" -> "Mod", "Weak neg" ->
    "Weak", "None" -> "No"), or None for a blank or an unknown word."""
    head = _clean(text).lower().split(" ")[0] if _clean(text) else ""
    return next((value for prefix, value in _PEAD_FROM_DRIFT if head == prefix), None)


def parse_extra(cell, has_column):
    """(fields, bad) for the combined export's extra columns (EXPORT_EXTRA_SPEC) of one row. `cell(name)` reads a
    cleaned cell by its lower-case column name, `has_column(name)` says whether the file has that column at all: a
    column the file lacks leaves its field None (an older export), so a tick column reads "No" only when the file
    has it. `bad` maps an export column to the values it could not read (kept as typed for a word, dropped for a
    number) -- the upload preview names them."""
    fields, bad = {}, {}
    for field, _label, column, kind, vocab, _unit, _desc in EXPORT_EXTRA_SPEC:
        if not has_column(column):
            fields[field] = None
            continue
        raw = cell(column)
        value = None
        if kind == "rs":
            value = parse_number_word(raw)[0]
        elif kind == "beta":
            value = parse_number_word(raw)[0]
        elif kind == "band":
            word = parse_number_word(raw)[1]
            value = parse_word(word, vocab) if word else None
            if word and value is None:
                value = word
                bad.setdefault(column.upper(), set()).add(word)
            fields[field] = value
            continue
        elif kind == "money":
            value = parse_money_figure(raw)
        elif kind == "pct":
            value = parse_signed_percent(_blank_dash(raw))
        elif kind == "num":
            value = parse_number(raw)
        elif kind == "int":
            value = parse_int(raw)
        elif kind == "text":
            value = _blank_dash(raw) or None
            fields[field] = value
            continue
        elif kind == "list":
            value = parse_scans(_blank_dash(raw)) or None
            fields[field] = value
            continue
        elif kind == "flag":
            fields[field] = "Yes" if _blank_dash(raw) else "No"
            continue
        elif kind == "stage":
            value = parse_wrap_stage(raw)
        elif kind == "word":
            text = _blank_dash(raw)
            value = parse_word(text, vocab) if text else None
            if text and value is None:
                value = text  # kept as typed, as the Curr / Prev words are
                bad.setdefault(column.upper(), set()).add(text)
            fields[field] = value
            continue
        if _blank_dash(raw) and value is None:
            bad.setdefault(column.upper(), set()).add(raw)
        fields[field] = value
    return fields, bad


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
    It also carries "filled_from_wrap": how many rows took CE / PEAD from the combined
    export's wrap_cheat / wrap_pead_drift because the file had no value of its own.

    Raises ValueError when the file cannot be this export (no Ticker or Stage column).
    """
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(raw))
    names = {str(h).strip().lower(): h for h in (reader.fieldnames or [])}
    if "ticker" not in names or "stage" not in names:
        raise ValueError(
            "This is not a Stage Analysis export: it needs a 'Ticker' and a 'Stage' column "
            f"(found: {', '.join(str(h) for h in (reader.fieldnames or [])) or 'no header'})."
        )

    def cell(row, name):
        key = names.get(name)
        return _clean(row.get(key)) if key else ""

    records, report = {}, {"rows": 0, "bad_stage": 0, "bad_values": {}, "filled_from_wrap": {"CE": 0, "PEAD": 0}}
    for row in reader:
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
            # The combined export (2026-12-19) has no CE or PEAD column: take them from the wrap-up's own cheat-entry
            # flag and post-earnings drift instead of blanking both for every stock (owner: "fill from wrap").
            if not value and column in ("ce", "pead"):
                value = (parse_word(cell(row, "wrap_cheat"), CE_VALUES) if column == "ce"
                         else pead_from_drift(cell(row, "wrap_pead_drift"))) or ""
                if value:
                    report["filled_from_wrap"][column.upper()] += 1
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
        # The combined export's extra columns (EXPORT_EXTRA_SPEC): every one stored, the screener's own fields untouched.
        extra, bad = parse_extra(lambda name: cell(row, name), lambda name: name in names)
        parsed.update(extra)
        for column, values in bad.items():
            report["bad_values"].setdefault(column, set()).update(values)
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


def merge_upload(existing, matched, filename="", now=None):
    """The file's contents after an upload: every matched ticker replaced, every other
    one kept as it was. Merged rather than replaced so a CSV exported from ONE
    watchlist does not blank the rest; each entry carries the date it was uploaded, so
    an old one is visible as old."""
    now = now or datetime.now(timezone.utc)
    stamp = now.strftime("%Y-%m-%d")
    tickers = dict(existing.get("tickers") or {})
    for ticker, fields in matched.items():
        tickers[ticker] = {**fields, "uploaded": stamp}
    meta = {"uploaded_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "source": _clean(filename)[:120],
            "tickers_updated": len(matched)}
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
        fill_export_fallbacks(row)
    return rows


# The old PEAD words, as PEAD Drift's (an upload without the wrap-up has only them).
_DRIFT_FROM_PEAD = {"Strong": "Strong", "Mod": "Moderate", "Weak": "Weak", "No": "None"}
# Fast / Med / Slow % and the row's weekly EMA fields they stand for (stock_data names them by slot, not period).
EMA_GAP_FIELDS = (("export_fast", "ema10"), ("export_med", "ema20"), ("export_slow", "ema40"))


def shown_rs_weekly(row):
    """The RS-W the table and Claude chat show: the export's weekly RS when the upload has one, else the screener's
    own (rs_weekly, which Trend, Conviction and alert rules keep using)."""
    value = row.get("export_rs")
    return value if value is not None else row.get("rs_weekly")


def pead_drift(row):
    """PEAD Drift as shown: the wrap-up's word, else the old PEAD word in PEAD Drift's terms (Mod -> Moderate)."""
    if row.get("wrap_pead_drift") not in (None, ""):
        return row["wrap_pead_drift"]
    return _DRIFT_FROM_PEAD.get(row.get("pead"), row.get("pead")) if row.get("pead") else None


def fill_export_fallbacks(row):
    """In place: each column that replaced a duplicate gets the screener's (or the older export's) value where this
    stock's upload has none -- Wrap Cheat Entry from CE, PEAD Drift from PEAD, Fast / Med / Slow % from the row's own
    weekly EMAs (EMA / close - 1, the export's sign: negative = price above the EMA). Returns the row."""
    if row.get("wrap_cheat") in (None, "") and row.get("cheat_entry"):
        row["wrap_cheat"] = row["cheat_entry"]
    if row.get("wrap_pead_drift") in (None, "") and row.get("pead"):
        row["wrap_pead_drift"] = pead_drift(row)
    close = row.get("last_close")
    for field, ema in EMA_GAP_FIELDS:
        try:
            if row.get(field) is None and close and row.get(ema):
                row[field] = round((float(row[ema]) / float(close) - 1) * 100, 1)
        except (TypeError, ValueError, ZeroDivisionError):
            pass
    return row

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
