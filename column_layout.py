"""The owner's column layout (2026-12-20): which columns the table shows, and in what order.

Agreed with the owner: the verdict and the Stage Analysis columns first, then the price today, results and management,
scans, analyst targets, technicals, performance, fundamentals, the rest of the TheWrap columns, and reference columns
last. Four columns that repeat another are hidden (`REPEAT_HIDDEN_LABELS`): a list cell already shows its "+N" count,
and the Stage cell carries the Stage 2 run's weeks (its hover the start date). Wrap Net was in the order, with its
Bullish / Bearish split on hover, until the owner dropped the export's signal counts on 2026-12-26.

`reorder` is applied ONCE to the saved layout (app.py, `layout_121926_applied` in column_prefs.json), so a column the
owner moves or hides afterwards stays where they put it. Labels, not keys: two of the columns are the owner's custom
columns, whose keys are per-install ids. A label this install does not have is skipped.

Stdlib only, and its own module for the reason watchlist_labels.py is: an edit in stock_data.py marks the snapshot stale.
"""

RECOMMENDED_LABELS = [
    # The verdict
    "Expert Take", "Conviction", "Sentiment", "TA Rules",
    # Stage Analysis
    "Stage", "Stage Mom", "S2 Status", "CE", "PEAD", "Stage Vol", "Wrap RS Band",
    # The price today
    "% Chg", "% Off 52W High",
    # Results and management
    "Curr Result", "Curr Mgmt", "Prev Result", "Prev Mgmt", "Results Date",
    # Scans
    "Strength Scans", "Scan Count", "Scans", "Wrap Match Count", "Wrap Scans", "Wrap Warnings",
    # Analyst targets
    "Target Upside %", "Target Avg", "Analysts", "Target Median", "Target Min", "Target Max",
    # Technicals
    "Tech Uptrend", "VStop Dir", "VStop Weeks Ago", "RS-W", "RSI-W", "RSI-M", "10 WEMA", "40 WEMA", "Net Vol 10D",
    "% above 52W Low", "Alerts",
    # Performance
    "Perf 1M %", "Perf 3M %", "Perf 6M %", "Perf 1Y %", "Perf 3Y %",
    # Fundamentals
    "Reported Qtr", "Qtr Revenue Growth %", "Qtr Profit Growth %", "Qtr EPS Growth %", "P/E (TTM)", "P/E (Fwd)",
    "P/B", "ROCE %", "ROE %", "CFO/OP 5Y", "EV/EBITDA", "P/Cashflow",
    # The rest of the TheWrap export
    "Wrap RS Rank", "Wrap RS Trend", "S2 Return %", "Sector", "Industry", "Wrap Extra Scans", "Delivery %",
    "ASM/ESM/GSM", "Days Flagged", "Board",
    # Reference
    "Notes", "Thesis", "Data Thru", "VStop-W", "Breakout Window", "26WH Distance", "52WH Distance",
]

# Shown inside another column, so hidden from the table (still filters): stage_analysis's default-hidden set.
from stage_analysis import DEFAULT_HIDDEN_LABELS as REPEAT_HIDDEN_LABELS  # noqa: E402

LAYOUT_FLAG = "layout_121926_applied"


def reorder(order, key_by_label):
    """The saved order (visible column keys) laid out as RECOMMENDED_LABELS: those columns first, in that order
    (a label this install lacks is skipped), then every other column the layout showed, in its own order, less the
    repeat columns. Nothing the layout showed is lost except those."""
    hidden = {key_by_label[lbl] for lbl in REPEAT_HIDDEN_LABELS if lbl in key_by_label}
    first = []
    for lbl in RECOMMENDED_LABELS:
        key = key_by_label.get(lbl)
        if key is not None and key not in first:
            first.append(key)
    rest = [k for k in order if k not in first and k not in hidden]
    return first + rest
