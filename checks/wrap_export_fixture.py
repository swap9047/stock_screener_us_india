"""An invented TradingView + TheWrap export for the Stage Analysis checks (owner, 2026-12-19).

The header is the real export's, in its order, except that the Wrap scan columns carry invented names (this repo is
public: no real scan name is written here). `export_csv` builds a file from rows; `row` gives a row whose every cell
has a plausible default, so a check names only the cells it is about.

Not a check itself (run_all.py runs test_*.py only).
"""

import csv
import io

SCANS = ["Scan Alpha", "Scan Beta", "Scan Gamma"]
HEADER = ([
    "Ticker", "Exchange", "Watchlists", "Fast", "Med", "Slow", "Beta", "stockscans_scans", "stockscans_scan_count",
    "Curr Mgmt Sentiment", "Curr Results", "Prev Mgmt Sentiment", "Prev Results", "Target Avg", "Target Median",
    "Target Min", "Target Max", "Analysts", "Target Upside %",
] + SCANS + [
    "Wrap Match Count", "wrap_combined_scans", "wrap_bullish", "wrap_bearish", "wrap_net", "wrap_stage",
    "wrap_stage2_status", "wrap_weeks_stage2", "wrap_rs_rank", "wrap_mom_rank", "wrap_rs_trend", "wrap_cheat",
    "wrap_vol_trend", "wrap_pead_drift", "wrap_result_date", "wrap_delivery_pct", "wrap_extra_scans",
    "wrap_extra_count", "wrap_warnings", "wrap_warning_count", "wrap_sector", "wrap_industry", "wrap_rs_band",
    "wrap_mom_phase", "wrap_avg_wkly_value", "wrap_stage2_run_start", "wrap_return_stage2_run", "wrap_mktcap",
    "wrap_asm_esm_gsm", "wrap_days_flagged", "wrap_board",
])
TICK = "\u2713"

# A Stage 2 stock in a continuing run, on the NSE main board, with no scans, warnings or targets.
DEFAULTS = {
    "Watchlists": "wl_a", "Fast": "+1.0%", "Med": "+2.0%", "Slow": "+3.0%", "Beta": "1.00 Medium",
    "stockscans_scans": "", "stockscans_scan_count": "0", "Curr Mgmt Sentiment": "Neutral", "Curr Results": "Average",
    "Prev Mgmt Sentiment": "Neutral", "Prev Results": "Average", "Wrap Match Count": "0", "wrap_combined_scans": "",
    "wrap_bullish": "10", "wrap_bearish": "2", "wrap_net": "8", "wrap_stage": "2", "wrap_stage2_status": "Continues trend",
    "wrap_weeks_stage2": "14", "wrap_rs_rank": "80.5", "wrap_mom_rank": "70.1", "wrap_rs_trend": "Rising",
    "wrap_cheat": "No", "wrap_vol_trend": "Rising", "wrap_pead_drift": "", "wrap_result_date": "4 Nov",
    "wrap_delivery_pct": "45.5", "wrap_extra_scans": "", "wrap_extra_count": "0", "wrap_warnings": "",
    "wrap_warning_count": "0", "wrap_sector": "Healthcare", "wrap_industry": "Pharma", "wrap_rs_band": "Strong",
    "wrap_mom_phase": "Accelerating", "wrap_avg_wkly_value": "100.5", "wrap_stage2_run_start": "2026-09-11",
    "wrap_return_stage2_run": "23.8", "wrap_mktcap": "4842.79", "wrap_asm_esm_gsm": "—", "wrap_days_flagged": "",
    "wrap_board": "Main board",
}


def row(ticker, exchange="NSE", cells=None, **kw):
    """One export row: DEFAULTS, then `cells` ({header: value}, for headers with spaces), then keyword cells."""
    return {"Ticker": ticker, "Exchange": exchange, **DEFAULTS, **(cells or {}), **kw}


def export_csv(rows, header=HEADER, bom=False):
    """The export file's text: `header`, then each row's cells in that order (a header a row lacks is blank)."""
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(header)
    for r in rows:
        w.writerow([r.get(h, "") for h in header])
    return ("\ufeff" if bom else "") + buf.getvalue()
