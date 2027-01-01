"""
Stock Watchlist — US & India dashboards + alert rule builder.

Run locally:   streamlit run app.py
Deploy free:   push this repo to GitHub, then deploy on
               https://share.streamlit.io (Streamlit Community Cloud).

Tabs:
  One per watchlist in markets.json (in that file's order), each benchmarked
  against its registered index; then two combined roll-ups (All Invested, All
  Watchlist, membership in watchlist_groups.json); then News and Alert Rules.
  Alert Rules builds watchlist-wide or per-ticker rules across every watchlist
  (saved to alerts_config.json). NOTE: this app does not send alerts on a
  schedule by itself (Streamlit Community Cloud has no background cron) -- the
  actual check is alert_check.py, run by GitHub Actions (daily-alerts.yml). The
  tab is for building rules, previewing what would fire right now, and sending
  a test Discord message.

Each market tab also has a custom filter builder: compare any metric against
another metric or a fixed value (e.g. "10 WEMA > 40 WEMA", "200 DSMA >= 200"),
combined with AND logic alongside the preset Above/Below/range filters.

Sidebar "Settings" opens a dialog where every calculation parameter (SMA
periods, RSI period, RS lookbacks, VStop length/factor, benchmarks) can be
edited -- changes are saved to settings.json and take effect on next refresh
-- plus a "Login (optional)" section to set/change/disable the username and
password gate directly from the UI (saves to a local auth_config.json).

For a Streamlit Cloud deployment, set AUTH_USERNAME / AUTH_PASSWORD as
Streamlit secrets instead (Settings dialog will say so if a secret is
already active) -- secrets persist across redeploys, a local file doesn't.
If no login is configured anywhere, the app is open.
"""

import copy
import hashlib
import hmac
import html
import re
import time
import traceback
import uuid
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st

try:
    from dotenv import load_dotenv
    load_dotenv(".env")
except Exception:
    pass


# --- Never mix a new app.py with old modules (2026-10-28) --------------------
# Streamlit re-reads this script on every run, but a module it imports stays in
# sys.modules until something reloads it. After the #24 deploy the running app
# took the new app.py with the OLD breadth_charts -- no style_results -- and
# every News tab load raised AttributeError until the app was rebooted. So:
# when any of the app's own modules (files next to this one) has changed on
# disk since this process last looked, ALL of them are dropped from
# sys.modules, and the imports below load the current files, in their own
# order, as on a fresh start. All of them, not only the changed ones: a module
# that did `from x import y` would otherwise keep the old x's y. Costs one stat
# per module per run; a reload happens only after a deploy.
import os as _os
import sys as _sys

_APP_DIR = _os.path.dirname(_os.path.abspath(__file__))


@st.cache_resource
def _local_source_stamps():
    """{module name: source mtime}, kept for the life of the server process."""
    return {}


def _drop_stale_local_modules():
    stamps = _local_source_stamps()
    local = {}
    for name, mod in list(_sys.modules.items()):
        path = getattr(mod, "__file__", None)
        if name != "__main__" and path and _os.path.dirname(_os.path.abspath(path)) == _APP_DIR:
            try:
                local[name] = _os.path.getmtime(path)
            except OSError:
                local[name] = None
    if any(name in stamps and stamps[name] != mtime for name, mtime in local.items()):
        for name in local:
            _sys.modules.pop(name, None)
        stamps.clear()
        return True
    stamps.update(local)
    return False


_drop_stale_local_modules()

from streamlit_sortables import sort_items

from stock_data import (
    load_watchlists, save_watchlist, save_watchlists, fetch_all_markets, validate_ticker, tradingview_url,
    load_settings, save_settings, DEFAULT_SETTINGS, get_benchmarks, get_filterable_metrics,
    load_markets_registry, load_data_snapshot, snapshot_is_usable, save_data_snapshot, INDEX_DEFINITIONS,
    rebuild_snapshot_for_market, fill_snapshot_gaps, reject_stale_rows,
    load_watchlist_groups, save_watchlist_groups, MIN_DAILY_BARS, snapshot_calc_matches,
    apply_view_fields_to_rows, calc_settings, calc_settings_diff,
    load_interested, load_ticker_index, DataFileError, read_json_strict, atomic_write_json,
    refresh_data_end_age, enrich_rows, data_end_is_stale, STALE_MISSED_SESSIONS,
)
from watchlist_labels import COMBINED_TAB_LABELS, watchlist_label_error
from breadth_math import compute_breadth, assemble_closes
import breadth_charts
import index_registry
import model_settings
import quarterly_results
import market_read
import page_copy
import llm_util
from alerts import (load_rules, save_rules, preview_rules, DISCORD_CONFIG_FILE,
                     send_discord_batch, build_discord_messages_for_rule, describe_schedule, DISCLAIMER,
                     NOTIFY_MODES, NOTIFY_MODE_LABELS, notify_mode, describe_notify_mode,
                     DAY_CODES, DEFAULT_DAYS, ALLOWED_HOURS, HOUR_LABELS,
                     compute_rule_truth, RULE_COLOR_HEX, _metrics_used_in_conditions,
                     active_alerts_for_prompt, alerts_text_for)

# Alerts-column color picker, shared by the add-rule builder and the
# existing-rule editor -- UI label <-> stored rule["color"] value ("green"/
# "red"/None). One definition so the two pickers can never drift apart.
RULE_COLOR_UI_OPTIONS = ["None", "🟢 Green", "🔴 Red"]
RULE_COLOR_UI_TO_VALUE = {"None": None, "🟢 Green": "green", "🔴 Red": "red"}
RULE_COLOR_VALUE_TO_UI = {v: k for k, v in RULE_COLOR_UI_TO_VALUE.items()}
from weekly_wrapup import (
    build_wrapup, eligible_rules, load_wrapup_state, _pretty_date,
    build_discord_messages as build_wrapup_messages,
)
from filters import (load_custom_filters, get_market_filters, save_market_filters, apply_filters, describe_filter,
                     describe_chain, describe_chain_with_values, passes_filter_chain, CATEGORICAL_METRICS,
                     TEXT_METRICS, parse_number_text, flatten_conditions)
import watchlist_moves
from github_sync import (get_github_config, get_data_repo_config, bootstrap_data_files, start_refresh_after_stage_upload,
                         push_all_config, trigger_github_workflow, pull_generated_files, SYNCABLE_FILES, WORKFLOW_GENERATED_FILES,
                         push_json_entry_changes, read_remote_json, read_remote_bytes, refresh_snapshot_from_repo,
                         unpushed_config_files, recent_merge_note, start_mcp_publish, MCP_PUBLISH_WORKFLOWS)
from news_summary import (load_news_summary, MARKET_LABELS, get_gemini_api_keys, resolve_news_scope, DEFAULT_NEWS_SCOPE_GROUP,
                          summary_with_source_links)
from expert_views import (load_expert_views, save_expert_views, analyze_single_ticker,
                          generate_expert_view, _is_valid_view, is_pending_view, apply_regenerated_view,
                          VERDICT_RULES, NEWS_RISK_RULES, EXPERT_NEWS_WINDOW_DAYS, EXPERT_STALE_DAYS, STAGES,
                          expert_take_for_row, _view_age_days, EXPERT_TAKE_EMOJI,
                          expert_view_has_news as _expert_view_has_news)
# The glossary and the per-signal "why" text, shared with market_api (what the research library reads).
from refresh_schedule import in_refresh_window, refresh_hours_since
import quick_filters
from glossary import (ema_col_labels, column_definitions, trend_tooltip, ta_rules_tooltip,
                      vol_trend_tooltip, tech_uptrend_tooltip, stage_tooltip)
from stage_analysis import (
    load_stage_analysis, save_stage_analysis, parse_stage_csv, stage_label, match_to_universe, merge_upload,
    upload_status as stage_upload_status, late_upload_notice as stage_late_notice,
    STAGE_ANALYSIS_FILE, COLUMN_DEFS as STAGE_COLUMN_DEFS, DEFAULT_VISIBLE_KEYS as STAGE_VISIBLE_KEYS,
    EXPORT_COLUMN_KEYS, TARGET_COLUMN_KEYS, wrap_scan_names, column_notice as stage_column_notice,
    listing_notices,
    DEFAULT_HIDDEN_LABELS as STAGE_HIDDEN_LABELS, unused_columns as unused_stage_columns, WRAP_FIELDS, KEPT_FIELDS,
)
from column_layout import reorder as reorder_columns, with_parked, LAYOUT_FLAG
from conviction import (
    normalize_groups as normalize_scan_groups, SCAN_GROUP_KEYS, SCAN_GROUP_LABELS, grouped_scans, conviction_hover,
    group_options as scan_group_options,
)
from fundamentals_eval import (
    load_fundamentals, save_fundamentals, SENTIMENT_STALE_DAYS,
    analyze_single_ticker_sentiment, _is_valid_view as _is_valid_sentiment_view,
    evidence_tag, sentiment_for_row, reasoning_note,
)
from custom_columns import (
    load_custom_columns, save_custom_columns, validate_formula, column_key, custom_column_name_error,
    FORMAT_CHOICES, CUSTOM_COLUMNS_FILE, apply_custom_columns_to_rows,
)
from ticker_notes import (
    load_ticker_notes, save_ticker_notes, set_ticker_note, get_ticker_note, get_ticker_flag, get_ticker_thesis,
    thesis_changes, apply_theses, apply_notes_to_rows, FLAG_CHOICES, FLAG_EMOJI, TICKER_NOTES_FILE,
)
import json
import os

st.set_page_config(page_title="Stock Watchlist", layout="wide")

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
AUTH_CONFIG_FILE = os.path.join(SCRIPT_DIR, "auth_config.json")
COLUMN_PREFS_FILE = os.path.join(SCRIPT_DIR, "column_prefs.json")


def load_column_prefs_full():
    """Column order and the per-market sort levels. Raises DataFileError on a
    corrupt file, like the other user-data loaders: silently returning {} would
    render the default layout and the very next render (the sort control
    persists on every run) would save that over the real prefs."""
    data = read_json_strict(COLUMN_PREFS_FILE, {})
    if isinstance(data, dict):
        return data
    return {"order": data} if data else {}

def update_column_prefs(key, value):
    data = load_column_prefs_full()
    data[key] = value
    atomic_write_json(COLUMN_PREFS_FILE, data)

def load_column_prefs():
    """Returns the saved column order (list of data keys, visible ones only,
    in display order) from column_prefs.json, or None if there's no file yet
    or it's malformed -- callers fall back to the built-in default order in
    that case. Unlike discord_config.json/auth_config.json, this file is NOT
    secret -- it's meant to be committed/pushed like watchlist.json etc. so
    a column layout set once (locally or on the deployed app) is shared by
    everyone who opens the app, not just the browser session that set it."""
    return load_column_prefs_full().get("order")


def save_column_prefs(order):
    update_column_prefs("order", order)


def _set_show_fundamentals(value):
    """Save the "Show fundamental columns" setting and rerun, for BOTH of its
    checkboxes (the sidebar column picker's and the one above the tabs).

    Each used to save on its own and rerun, and the OTHER checkbox -- keyed, so
    seeded from session_state rather than from settings.json -- still held the
    old value, saw it differ from the file, and saved it straight back: neither
    toggle ever stuck (found 2026-10-03, reproduced headlessly). Dropping both
    widgets' state makes both re-seed from the file on the next run."""
    settings = load_settings()
    settings["show_fundamental_columns"] = value
    save_settings(settings)
    for key in ("show_fundamental_columns_toggle", "dash_show_fundamental_columns_toggle"):
        st.session_state.pop(key, None)
    st.rerun()



class _Contained:
    """`with tab, _Contained("The News tab"):` -- one part of the page that fails
    shows an error in its own place instead of ending the run.

    Every tab body, the dashboard controls and each sidebar panel run in one long
    script. Before 2026-11-22 a single bad row (a snapshot row without
    rsi14_daily raised KeyError in the filter loop) stopped the script at that
    tab: every later tab, Alert Rules AND the end-of-run push of edited config
    never ran, so an edit made on that run stayed on the container. Only
    Exception is caught: st.rerun() and st.stop() raise RerunException /
    StopException, which are BaseException subclasses in Streamlit (checked on
    1.63), and they must pass through. The traceback goes into a collapsed
    expander, and to the server log, rather than st.exception, so the page keeps
    one short line per failed part."""

    def __init__(self, what, where=None):
        self.what = what
        self.where = where
        self.failed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None or not issubclass(exc_type, Exception):
            return False
        self.failed = True
        detail = "".join(traceback.format_exception(exc_type, exc, tb))
        print(f"[contained] {self.what} failed:\n{detail}")
        box = self.where if self.where is not None else st
        try:
            box.error(f"{self.what} could not be shown ({exc_type.__name__}: {str(exc)[:200]}). "
                      "The rest of the app is unaffected.")
            with box.expander("Error details", expanded=False):
                st.code(detail, language=None)
        except Exception:
            pass
        return True



def _queue_flash(where, kind, text):
    """Keep a message for the run AFTER the coming st.rerun(), shown by
    _show_flash(where). A message drawn and then followed by st.rerun() is gone
    before it can be read -- the rerun clears the page -- and a time.sleep(1) in
    between only made the save slower: a dropped ticker ("doesn't return any
    price data -- dropping it"), a failed push or a short history flashed for a
    second, or not at all (found 2026-11-22). `kind` is "success", "info",
    "warning" or "error"; `where` names the place that shows it ("sidebar", a
    market key, "dashboard")."""
    st.session_state.setdefault("_flash_msgs", {}).setdefault(where, []).append((kind, text))


def _show_flash(where, box=None):
    """Draw and forget the messages _queue_flash kept for `where`."""
    queued = st.session_state.get("_flash_msgs") or {}
    msgs = queued.pop(where, None)
    for kind, text in msgs or ():
        getattr(box if box is not None else st, kind)(text)



# Files read by every tab's table, AI controls and Expert Views cards, parsed
# once per script run instead of once per tab (11 tabs, each re-reading the same
# ~100 KB+ JSON several times). A plain module-level dict: Streamlit re-executes
# this script in a fresh namespace on every run, so the memo never outlives the
# run. Read-only callers only -- every path that writes these files ends with
# st.rerun(), which starts a run with an empty memo.
_RUN_LOADS = {}


def _run_load(name, loader):
    if name not in _RUN_LOADS:
        _RUN_LOADS[name] = loader()
    return _RUN_LOADS[name]


# ---------- auth gate ----------


def get_auth_credentials():
    """Returns (username, password) if login is configured, else (None, None)
    meaning the app is open (no login required) -- the default for local dev."""
    try:
        if "AUTH_USERNAME" in st.secrets and "AUTH_PASSWORD" in st.secrets:
            return st.secrets["AUTH_USERNAME"], st.secrets["AUTH_PASSWORD"]
    except Exception:
        pass
    if os.path.exists(AUTH_CONFIG_FILE):
        try:
            with open(AUTH_CONFIG_FILE) as f:
                cfg = json.load(f)
            u, p = cfg.get("username"), cfg.get("password")
            if u and p:
                return u, p
        except Exception:
            pass
    return None, None


REMEMBER_COOKIE_NAME = "swa_remember"
REMEMBER_STORAGE_KEY = "swa_remember"
REMEMBER_DAYS = 30


def _remember_signature(username, expiry_iso, secret):
    msg = f"{username}|{expiry_iso}".encode()
    return hmac.new(secret.encode(), msg, hashlib.sha256).hexdigest()


def _make_remember_token(username, secret, days=REMEMBER_DAYS):
    """A signed, stateless 'remember me' token -- no server-side session
    store needed. Signed with the account password itself, so rotating the
    password automatically invalidates every outstanding 'stay signed in'
    cookie, everywhere, without needing to track/revoke sessions."""
    expiry_iso = (datetime.now(timezone.utc) + timedelta(days=days)).isoformat()
    sig = _remember_signature(username, expiry_iso, secret)
    return json.dumps({"u": username, "exp": expiry_iso, "sig": sig})


def _verify_remember_token(token_value, expected_username, secret):
    if not token_value:
        return False
    try:
        data = json.loads(token_value)
        username, expiry_iso, sig = data["u"], data["exp"], data["sig"]
    except Exception:
        return False
    if username != expected_username:
        return False
    try:
        expiry = datetime.fromisoformat(expiry_iso)
    except Exception:
        return False
    if datetime.now(timezone.utc) > expiry:
        return False
    expected_sig = _remember_signature(username, expiry_iso, secret)
    return hmac.compare_digest(sig, expected_sig)


def _query_param_token_key():
    return "_swa_t"


def _set_auth_token(token):
    """Persists the remember-me token on the device. Uses
    st.html(unsafe_allow_javascript=True) so the script runs in the app's own
    top-level document, writing both a real browser cookie and a localStorage
    entry. Community Cloud strips cookies from what the server sees
    (st.context.cookies is empty there), so the query param -- re-injected by
    _restore_stored_token() on later visits -- is the reliable channel there.
    A short delayed reload lets the JS write finish before the page reruns."""
    from urllib.parse import quote
    encoded = quote(token, safe="")
    js_token = json.dumps(token)
    st.html(
        f"<script>"
        f'document.cookie = "{REMEMBER_COOKIE_NAME}={encoded}; path=/; max-age={REMEMBER_DAYS * 86400}; SameSite=Lax";'
        f"try {{ localStorage.setItem({REMEMBER_STORAGE_KEY!r}, {js_token}); }} catch(e) {{}}"
        f"setTimeout(function() {{ window.location.reload(); }}, 150);"
        f"</script>",
        unsafe_allow_javascript=True,
    )
    st.session_state["_remember_token"] = token
    st.query_params[_query_param_token_key()] = token


def _clear_auth_token():
    """Clears the remember-me token from wherever it was stored."""
    if _query_param_token_key() in st.query_params:
        del st.query_params[_query_param_token_key()]
    st.session_state.pop("_remember_token", None)
    st.html(
        f"<script>"
        f'document.cookie = "{REMEMBER_COOKIE_NAME}=; path=/; max-age=0; SameSite=Lax";'
        f"try {{ localStorage.removeItem({REMEMBER_STORAGE_KEY!r}); }} catch(e) {{}}"
        f"setTimeout(function() {{ window.location.reload(); }}, 150);"
        f"</script>",
        unsafe_allow_javascript=True,
    )


def _restore_stored_token():
    """Renders an invisible script that, on a fresh visit, re-injects a
    locally-stored remember-me token (localStorage or cookie) into the URL as
    ?_swa_t=... and reloads. Community Cloud strips cookies from the server's
    view, so the token is read back from the query param instead. Runs before
    the login form renders to minimize any login-screen flash."""
    qp_key = _query_param_token_key()
    st.html(
        "<script>"
        "(function() {"
        "  var tok = null;"
        f"  try {{ tok = localStorage.getItem({REMEMBER_STORAGE_KEY!r}); }} catch(e) {{}}"
        "  if (!tok) {"
        f"    var m = document.cookie.match(/(?:^|;\\s*){REMEMBER_COOKIE_NAME}=([^;]*)/);"
        "    if (m) tok = decodeURIComponent(m[1]);"
        "  }"
        f"  if (tok && !new URLSearchParams(window.location.search).has({qp_key!r})) {{"
        "    var sep = window.location.href.indexOf('?') === -1 ? '?' : '&';"
        "    window.location.replace(window.location.href + sep + "
        f"{qp_key!r} + '=' + encodeURIComponent(tok));"
        "  }"
        "})();"
        "</script>",
        unsafe_allow_javascript=True,
    )


def _get_stored_token(username, password):
    """Retrieves and validates the stored remember-me token from all
    possible locations: query params (the reliable channel on Cloud, re-
    injected from localStorage by _restore_stored_token), session state, and
    browser cookies (works locally; Community Cloud strips them server-side).
    Returns the token string if valid, or None."""
    from urllib.parse import unquote

    candidates = []

    # 1. Query param (primary channel on Streamlit Cloud)
    qp = st.query_params.get(_query_param_token_key())
    if qp:
        candidates.append(qp)

    # 2. Session state (in-session memory)
    ss = st.session_state.get("_remember_token")
    if ss:
        candidates.append(ss)

    # 3. Browser cookie (local dev; empty on Community Cloud)
    raw = st.context.cookies.get(REMEMBER_COOKIE_NAME)
    if raw:
        candidates.append(unquote(raw))

    for token in candidates:
        if _verify_remember_token(token, username, password):
            return token
    return None


def require_login():
    username, password = get_auth_credentials()
    if not username or not password:
        return  # no credentials configured anywhere -> open access
    if st.session_state.get("authenticated"):
        return

    # Check all stored token locations (cookie, query param, session state)
    token = _get_stored_token(username, password)
    if token:
        st.session_state.authenticated = True
        # Ensure token is also in session state for this session
        st.session_state["_remember_token"] = token
        # Drop the token from the address bar once it has done its job. It is
        # re-injected from localStorage on the next fresh visit
        # (_restore_stored_token), and this session keeps it in session_state.
        # Left in the URL, a copied link or browser history carried a working
        # 30-day sign-in to whoever received it.
        if _query_param_token_key() in st.query_params:
            del st.query_params[_query_param_token_key()]
        return

    # No token seen yet. On Cloud the server can't read cookies, so if the
    # device still holds a saved token (localStorage/cookie), re-inject it
    # into the URL as ?_swa_t= and reload before showing the login form.
    _restore_stored_token()

    st.title("Stock Watchlist")
    st.subheader("Sign in")
    with st.form("login_form"):
        u = st.text_input("Username")
        p = st.text_input("Password", type="password")
        remember = st.checkbox("Stay signed in on this device for 30 days", value=True)
        submitted = st.form_submit_button("Sign in", type="primary")
    if submitted:
        # Constant-time comparison, so response timing can't leak how much of
        # the username/password matched.
        if hmac.compare_digest(str(u), str(username)) and hmac.compare_digest(str(p), str(password)):
            st.session_state.authenticated = True
            if remember:
                token = _make_remember_token(username, password)
                _set_auth_token(token)
                # JS saves the token (cookie + localStorage) and reloads;
                # session state keeps this session authenticated meanwhile.
                st.stop()
            else:
                st.rerun()
        else:
            st.error("Incorrect username or password.")
    st.stop()


def render_logout_button():
    """Sidebar 'Log out' -- only shown once login is actually configured
    (get_auth_credentials returns real values), since there's nothing to
    log out of on an open/no-auth deployment."""
    username, password = get_auth_credentials()
    if not username or not password:
        return
    if not st.session_state.get("authenticated"):
        return
    if st.sidebar.button("Log out", width="stretch"):
        st.session_state.authenticated = False
        # The click already triggered this rerun; _clear_auth_token's JS
        # removes the token (cookie + localStorage) and reloads to login.
        _clear_auth_token()


require_login()

# ---------- the Scan matrix view ----------
# Two views behind one switch (owner, 2027-01-01): this app, or the copy the owner's Scan matrix page sends after each
# refresh (page_copy.py), for a computer that can't open claude.ai. The switch is bound to the address (?view=...), so
# the view can be bookmarked and comes back after the sign-in reload. The copy is drawn BEFORE anything is loaded and the
# run ends there: it opens without the watchlists, and no data file is read or saved on such a run.
APP_VIEWS = ("Screener", "Scan matrix")


def _render_page_copy():
    """The stored copy over the whole window, or one line saying why there is none."""
    url, token = llm_util._usage_endpoint(), os.environ.get("MARKET_API_TOKEN", "").strip()
    if not (url and token):
        st.info("To show the Scan matrix here, add MARKET_API_URL and MARKET_API_TOKEN to this app's secrets (the same "
                "values the transcription app uses).")
        return
    with st.spinner("Opening the latest copy..."):
        record, why = page_copy.fetch(url, token)
    if record is None:
        st.info("No copy has arrived yet. Open the Scan matrix page in Claude and press Refresh, or press Send to "
                "screener app under its How it works tab." if why == "none"
                else f"The copy couldn't be opened ({why}).")
        st.button("Try again", key="page_copy_again")
        return
    # st.html applies a <style> block (st.markdown strips it). The switch moves into Streamlit's own top bar (3.75rem),
    # which would otherwise cover half of it, and the frame takes the rest of the window.
    st.html("<style>.stMainBlockContainer{padding:3.75rem 0 0;max-width:none}"
            ".stMainBlockContainer>.stVerticalBlock{gap:0}"
            ".st-key-app_view_bar{position:fixed;top:.65rem;left:1rem;width:auto;z-index:999999}"
            ".st-key-page_copy iframe{height:calc(100dvh - 3.75rem)!important;display:block}</style>")
    with st.container(key="page_copy"):
        st.iframe(page_copy.frame_html(record), height=800)


with st.container(key="app_view_bar"):
    st.segmented_control("View", APP_VIEWS, default=APP_VIEWS[0], required=True, key="view", bind="query-params",
                         label_visibility="collapsed")
if st.session_state.get("view") == APP_VIEWS[1]:
    # Nothing below is drawn on this run, and a keyed widget that isn't drawn loses its value: keep the open tab.
    if "main_tabs" in st.session_state:
        st.session_state["main_tabs"] = st.session_state["main_tabs"]
    _render_page_copy()
    st.stop()

# ---------- helpers ----------


@st.cache_data(show_spinner="Fetching latest prices...")
def cached_fetch_all(refresh_nonce, watchlists_json, settings_json):
    # NOTE: refresh_nonce and settings_json must NOT be prefixed with "_" --
    # Streamlit's cache_data excludes underscore-prefixed params from the
    # cache key hash, which would silently break cache-busting (see
    # _bump_refresh() for why refresh_nonce -- a fresh uuid per refresh event,
    # not a small incrementing counter -- is used here at all: a counter that
    # predictably restarts at 0/1/2... per session causes different
    # sessions' first-ever refresh to collide on the same cache entry).
    # Settings are included in the key too, so changing calculation
    # parameters always forces a fresh fetch.
    watchlists = json.loads(watchlists_json)
    settings = json.loads(settings_json)
    combined, as_of, per_market = fetch_all_markets(watchlists, settings=settings)
    return as_of, per_market


def _bump_refresh():
    """Marks that this session should bypass the daily snapshot and do a live
    fetch (refresh_token), AND forces cached_fetch_all() to actually run a
    fresh fetch instead of reusing a cached result (refresh_nonce).

    These are two different jobs and need two different values: refresh_token
    only needs to flip away from 0 (checked via `== 0` elsewhere to decide
    snapshot vs. live-fetch), but using it ALSO as cached_fetch_all's
    cache-busting argument is a bug -- st.cache_data's cache is keyed on
    argument values only, not per-session, so two different users' (or two
    reloads') first-ever refresh both land on refresh_token=1 with identical
    watchlists/settings and collide onto the SAME cache entry. Whoever's
    fetch got cached first (even a transient rate-limited/bad one) then gets
    served to everyone else's "fresh" refresh too, indefinitely, until that
    exact (token, watchlists, settings) combination changes. refresh_nonce is
    a fresh uuid every time, so it can never collide with a previous refresh."""
    st.session_state.refresh_token += 1
    st.session_state.refresh_nonce = uuid.uuid4().hex


def _persist_and_serve(per_market, as_of, settings, short_history=None, provenance=None):
    """Writes a freshly-computed fetch result to data_snapshot.json AND stashes
    it in session state so the rerun following the action serves this exact
    result instead of fetching again. Called by the Refresh Data button and
    watchlist-save: those actions are the allowed live-fetch triggers, and the
    persisted snapshot also keeps later login/reloads clean."""
    generated_at = save_data_snapshot(as_of, per_market, settings=settings, short_history=short_history,
                                      provenance=provenance)
    # Held only until data_snapshot.json is at least this new -- which is
    # normally the very next run. See the snapshot-selection block below.
    st.session_state["_served_snapshot"] = (as_of, per_market, generated_at)
    st.session_state["last_refresh_summary"] = {
        "as_of": as_of,
        "per_market_counts": {mkt: len(rows) for mkt, rows in per_market.items()},
        "total": sum(len(rows) for rows in per_market.values()),
    }


def get_discord_webhook():
    try:
        if "DISCORD_WEBHOOK_URL" in st.secrets:
            return st.secrets["DISCORD_WEBHOOK_URL"]
    except Exception:
        pass
    if os.path.exists(DISCORD_CONFIG_FILE):
        try:
            with open(DISCORD_CONFIG_FILE) as f:
                return json.load(f).get("webhook_url")
        except Exception:
            return None
    return None


def parse_filter_value_text(text):
    """Converts a typed 'Value' field (filter/alert condition builders) to a
    float when it looks numeric, otherwise keeps it as a stripped string
    (e.g. "Yes" for Tech Uptrend). The word->0/1 mapping itself happens at
    compare time in filters._coerce_fixed_value, since that needs the row's
    live metric_a value to know whether "Yes" should mean 1.

    Numbers are read by filters.parse_number_text, the same parser the engine
    applies at compare time, so "1,000,000", "5%", "10L" and "2Cr" are saved as
    numbers (2026-11-22; they used to be saved as text and compared as text)."""
    text = (text or "").strip()
    number = parse_number_text(text)
    return number if number is not None else text


def save_discord_webhook_local(url):
    with open(DISCORD_CONFIG_FILE, "w") as f:
        json.dump({"webhook_url": url}, f, indent=2)


def save_auth_credentials_local(username, password):
    with open(AUTH_CONFIG_FILE, "w") as f:
        json.dump({"username": username, "password": password}, f, indent=2)


def clear_auth_credentials_local():
    if os.path.exists(AUTH_CONFIG_FILE):
        os.remove(AUTH_CONFIG_FILE)


_SUMMARY_TEXT_RE = re.compile(r"<summary\b[^>]*>(.*?)</summary>", re.DOTALL)


def _plain_text(val):
    """Trend/Vol Trend/Tech Uptrend cells are wrapped in a <details><summary>
    disclosure (see with_tooltip) -- unwrap back to the plain label so the
    coloring logic below (which compares against exact label strings like
    "Strong Uptrend") keeps working."""
    if isinstance(val, str):
        m = _SUMMARY_TEXT_RE.search(val)
        if m:
            return html.unescape(m.group(1))
    return val


# TA Rules cell colours, copied from the flowchart's outcome boxes (Momentum
# Fading and Maintain/Add share its purple).
TA_RULES_COLORS = {
    "Bullish Signal": "#1e8449", "Wait/Watch": "#138d75", "Be Cautious": "#d35400",
    "Momentum Fading": "#7d3c98", "Maintain/Add": "#7d3c98", "Exit": "#c0392b",
}


# Stage Analysis cell colours (see style_row): green for Stage 2 / strong momentum,
# red for Stage 4 / weak, amber in between.
STAGE_COLORS = {"S2 Advancing": "#1e8449", "S1 Accumulation": "#9a7d0a",
                "S3 Distribution": "#d35400", "S4 Decline": "#c0392b"}
STAGE_MOM_COLORS = {"Accelerating": "#1e8449", "Recovering": "#138d75",
                    "Losing momentum": "#d35400", "Declining": "#c0392b"}
# PEAD (the TheWrap export's signed drift, 2026-12-19): up green, down orange/red, a word with no direction amber.
PEAD_COLORS = {"Strong positive": "#1e8449", "Moderate positive": "#138d75", "Weak positive": "#138d75",
               "Strong": "#9a7d0a", "Moderate": "#9a7d0a", "Weak": "#9a7d0a",
               "Weak negative": "#d35400", "Moderate negative": "#c0392b", "Strong negative": "#c0392b"}
# The rest of the TheWrap export's words (2026-12-19), best-first like their value lists.
S2_STATUS_COLORS = {"Continues trend": "#1e8449", "Resumed": "#138d75", "Re-entry": "#138d75", "Removed": "#c0392b"}
RS_BAND_COLORS = {"Elite": "#1e8449", "Strong": "#138d75", "Above average": "#9a7d0a", "Below average": "#d35400",
                  "Weak": "#c0392b", "Very weak": "#c0392b"}
RS_TREND_COLORS = {"Sustained rise": "#1e8449", "Rising": "#138d75", "Falling": "#d35400", "Sustained fall": "#c0392b"}
# Stage Vol (the indicator's volume word), best-first like the value list: a surge and
# growing volume green, flat volume amber, shrinking volume orange, dried-up volume red.
STAGE_VOL_COLORS = {"Explosive": "#1e8449", "Rising": "#138d75", "Stable": "#9a7d0a",
                    "Declining": "#d35400", "Drying Up": "#c0392b"}


# Management's tone and the results' quality (the export's six columns of 2026-11-29), best-first like the
# value lists in stage_analysis: green for the top two, amber in the middle, orange then red for the bad end.
# A results cell the indicator has not filled yet ("Pending") is grey, as a missing value is not a bad one.
MGMT_COLORS = {"Bullish": "#1e8449", "Optimistic": "#138d75", "Neutral": "#9a7d0a",
               "Cautious": "#d35400", "Bearish": "#c0392b", "Poor": "#c0392b"}
RESULT_COLORS = {"Excellent": "#1e8449", "Strong": "#138d75", "Average": "#9a7d0a", "Neutral": "#9a7d0a",
                 "Weak": "#d35400", "Poor": "#c0392b", "Pending": "#7f8c8d"}
# How many of the export's scans a stock passes (owner, 2026-11-29): none grey, one or two amber, three to five
# green, six or more dark green and bold.
SCAN_COUNT_BANDS = ((6, "#1e8449", 700), (3, "#138d75", 600), (1, "#9a7d0a", 600), (0, "#7f8c8d", 400))


def scan_count_style(value):
    """The CSS of a Scan Count cell, or "" for a blank/NaN: the band's colour and weight."""
    try:
        n = float(value)
    except (TypeError, ValueError):
        return ""
    if n != n:      # NaN
        return ""
    for floor, color, weight in SCAN_COUNT_BANDS:
        if n >= floor:
            return f"color:{color};font-weight:{weight}"
    return ""


def scans_cell(row, groups=None):
    """The Scans cell: the first two scan names and "+N" for the rest, the whole list on hover (and in the
    click-to-open body for touch), grouped the way Settings' Scan groups count them (conviction.grouped_scans:
    Strength, Ownership buying / selling, Growth, then Not counted) once any group is set. A ticker the upload
    gives no scans shows a dash."""
    names = row.get("scans") or []
    if not names:
        return "—"
    shown = ", ".join(names[:2]) + (f" +{len(names) - 2}" if len(names) > 2 else "")
    if any(normalize_scan_groups(groups).values()):
        tip = f"{len(names)} scan(s) passed:" + "".join(
            f"\n{heading}: {', '.join(found)}" for heading, found in grouped_scans(row, groups))
    else:
        tip = f"{len(names)} scan(s) passed:\n" + "\n".join(f"• {n}" for n in names)
    return with_tooltip(shown, tip, nowrap=True)


# The TheWrap export's list columns (2026-12-19) and how their hover names what the names are.
WRAP_LIST_CELLS = {"wrap_scans": "Wrap scan(s) matched", "wrap_extra_scans": "further screen(s)",
                   "wrap_warnings": "warning(s)"}


def wrap_list_cell(row, key):
    """A TheWrap list cell (Wrap Scans, Wrap Extra Scans, Wrap Warnings; 2026-12-19): the first two names and "+N"
    for the rest, every name on hover. An empty list (checked, none) and a row with no Wrap data show a dash."""
    names = row.get(key) or []
    if not names:
        return "—"
    shown = ", ".join(names[:2]) + (f" +{len(names) - 2}" if len(names) > 2 else "")
    return with_tooltip(shown, f"{len(names)} {WRAP_LIST_CELLS.get(key, 'item(s)')}:\n"
                        + "\n".join(f"• {n}" for n in names), nowrap=True)


def style_row(row, ema_labels):
    styles = [""] * len(row)
    # If there are duplicate 'Last' columns, row["Last"] might be a Series.
    # Take the first one if that happens.
    last = row["Last"]
    if isinstance(last, pd.Series):
        last = last.iloc[0]
        
    ema_cols = set(ema_labels.values())
    for i, col in enumerate(row.index):
        # Access by index rather than label to avoid returning a Series
        # when duplicate column names exist in the DataFrame.
        val = row.iloc[i]
        # Colour by the visible label only, never the hover text inside the same HTML (2026-11-29 review): a
        # Conviction hover can name a scan with "High" in it, and an Expert Take note says "Written for Accumulate"
        # under a Hold -- matched against the whole cell, either painted the wrong colour.
        if col in ("Trend", "Vol Trend", "Tech Uptrend", "Net Vol 10D", "TA Rules", "Stage", "Conviction", "Expert Take"):
            val = _plain_text(val)
        if col in ema_cols and pd.notna(val):
            styles[i] = "color:#c0392b;font-weight:600" if last < val else "color:#1e8449;font-weight:600"
        elif col in ("RSI-D", "RSI-W", "RSI-M") and pd.notna(val):
            if val <= 30:
                styles[i] = "color:#1e8449;font-weight:600"
            elif val >= 70:
                styles[i] = "color:#c0392b;font-weight:600"
        elif col in ("RS-D", "RS-W", "RS-M") and pd.notna(val):
            styles[i] = "color:#1e8449;font-weight:600" if val > 0 else ("color:#c0392b;font-weight:600" if val < 0 else "")
        elif col == "VStop Dir" and val in ("Up", "Down"):
            styles[i] = "color:#1e8449;font-weight:600" if val == "Up" else "color:#c0392b;font-weight:600"
        elif col == "Data Thru" and isinstance(val, str) and val != "—":
            # Missed weekday sessions, in ET -- see stock_data.data_end_is_stale.
            if data_end_is_stale(val):
                styles[i] = "color:#c0392b;font-weight:600"
        elif col == "Trend" and isinstance(val, str):
            trend_colors = {
                "Strong Uptrend": "#145a32", "Uptrend": "#1e8449", "Mixed": "#9a7d0a",
                "Downtrend": "#c0392b", "Strong Downtrend": "#7b241c",
            }
            color = trend_colors.get(val)
            if color:
                styles[i] = f"color:{color};font-weight:700"
        elif col in ("% Chg", "Qtr Profit Growth %", "Qtr Revenue Growth %",
                     "Perf 1W %", "Perf YTD %", "Perf 1M %", "Perf 3M %", "Perf 6M %", "Perf 1Y %") and pd.notna(val):
            styles[i] = "color:#1e8449;font-weight:600" if val > 0 else ("color:#c0392b;font-weight:600" if val < 0 else "")
        elif col == "TA Rules" and isinstance(val, str):
            # The colours of the flowchart's own outcome boxes.
            color = TA_RULES_COLORS.get(val)
            if color:
                styles[i] = f"color:{color};font-weight:700"
        elif col == "Vol Trend" and isinstance(val, str):
            vol_colors = {"Exploding": "#1e8449", "Declining": "#c0392b"}
            color = vol_colors.get(val)
            if color:
                styles[i] = f"color:{color};font-weight:600"
        elif col == "Tech Uptrend" and val == "Yes":
            styles[i] = "color:#1e8449;font-weight:700"
        elif col == "Net Vol 10D" and isinstance(val, str):
            net_colors = {"Positive": "#1e8449", "Negative": "#c0392b"}
            color = net_colors.get(val)
            if color:
                styles[i] = f"color:{color};font-weight:600"
        elif col == "Stage" and isinstance(val, str):
            # Stage 2 is the one worth owning, 4 the one to avoid; 1 and 3 are the
            # transitions either side of it. The cell reads "S2 Advancing · 14w" (weeks in
            # the stage): coloured by the stage before the dot.
            current = val.split("·")[0].strip()
            color = next((c for name, c in STAGE_COLORS.items() if current.startswith(name)), None)
            if color:
                styles[i] = f"color:{color};font-weight:700"
        elif col == "Stage Mom" and isinstance(val, str):
            color = STAGE_MOM_COLORS.get(val)
            if color:
                styles[i] = f"color:{color};font-weight:600"
        elif col == "Stage Vol" and isinstance(val, str):
            color = STAGE_VOL_COLORS.get(val)
            if color:
                styles[i] = f"color:{color};font-weight:600"
        elif col in ("PEAD", "S2 Status", "Wrap RS Band", "Wrap RS Trend") and isinstance(val, str):
            color = {"PEAD": PEAD_COLORS, "S2 Status": S2_STATUS_COLORS, "Wrap RS Band": RS_BAND_COLORS,
                     "Wrap RS Trend": RS_TREND_COLORS}[col].get(val)
            if color:
                styles[i] = f"color:{color};font-weight:600"
        elif col in ("Curr Mgmt", "Prev Mgmt") and isinstance(val, str):
            color = MGMT_COLORS.get(val)
            if color:
                styles[i] = f"color:{color};font-weight:600"
        elif col in ("Curr Result", "Prev Result") and isinstance(val, str):
            color = RESULT_COLORS.get(val)
            if color:
                styles[i] = f"color:{color};font-weight:600"
        elif col == "Wrap Match Count":
            # The owner's own scans (2026-12-19), on Scan Count's old bands: 0 grey, 1-2 amber, 3+ green.
            styles[i] = scan_count_style(val)
        elif col == "Strength Scans":
            # The colour bands moved here from Scan Count (2026-11-29): this is the count Conviction uses; Scan
            # Count is the export's plain total, growth and ownership scans included.
            styles[i] = scan_count_style(val)
        elif col == "CE" and val == "Yes":
            styles[i] = "color:#1e8449;font-weight:700"
        elif col == "Alerts" and isinstance(val, str) and val not in ("—", ""):
            styles[i] = "color:#8e44ad;font-weight:600"
        elif col == "Conviction" and isinstance(val, str):
            _color = CONVICTION_COLORS.get(val.strip())
            if _color:
                styles[i] = f"color:{_color};font-weight:700"
        elif col in ("Expert Take", "Expert Action") and isinstance(val, str):
            if "Accumulate" in val:
                styles[i] = "color:#1e8449;font-weight:700"
            elif "Caution" in val:
                styles[i] = "color:#c0392b;font-weight:700"
            elif "Hold" in val:
                styles[i] = "color:#d4ac0d;font-weight:700"
            elif "Failed" in val:
                styles[i] = "color:#e67e22;font-weight:700"
    return styles


def _note_preview(text, limit=40):
    """Short, table-cell-friendly preview of a ticker's free-text note --
    see with_tooltip, used right after this to show the full text on
    hover/tap when it's been truncated."""
    if not text:
        return "—"
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


# Conviction's colours (2026-11-29): green, amber, red, like Expert Take's.
CONVICTION_COLORS = {"High": "#1e8449", "Medium": "#9a7d0a", "Low": "#c0392b"}


def with_tooltip(display_value, tooltip_text, nowrap=False):
    """Wraps a cell's display text so the cell itself stays compact (just the
    label, e.g. "Uptrend") while the full breakdown is reachable two ways:
    a native hover tooltip (title=...) for desktop, and a click-to-expand
    <details>/<summary> disclosure for mobile/touch, where hover tooltips
    don't fire at all. <details>/<summary> need no CSS/JS -- important
    because Streamlit's markdown renderer strips <style>/<script> tags
    outright even with unsafe_allow_html=True (see sticky_header_html's
    docstring for the same constraint).

    IMPORTANT: the title attribute uses the `&#10;` entity instead of a raw
    "\\n" for line breaks. A literal blank line ("\\n\\n", which
    trend_tooltip's section separator produces) embedded in raw HTML makes
    Streamlit's/CommonMark's HTML-block parser treat the blank line as the
    end of the raw-HTML block -- everything after it then gets dumped back
    out as plain visible markdown text instead of staying hidden inside the
    attribute (this was the exact bug: the "Strong also needs BOTH..." tail
    spilling into the cell). Encoding newlines as an entity means the
    generated markup never contains a literal blank line, so it can't
    happen. The expandable body below uses real <br> tags instead (safe --
    those are tag content, not an attribute value).

    `nowrap` keeps the visible label on one line, e.g. TA Rules' "Momentum
    Fading", which otherwise broke onto two lines in a squeezed table. It is
    set on the <summary> itself, inline: a column-level style from style_row
    would go through the Styler's <style> block (see sticky_header_html). The
    expanded body keeps white-space:normal, so it still wraps."""
    value_esc = html.escape(str(display_value))
    if not tooltip_text:
        return f'<span style="white-space:nowrap">{value_esc}</span>' if nowrap else value_esc
    tooltip_esc = html.escape(tooltip_text)
    title_attr = tooltip_esc.replace("\n", "&#10;")
    body_html = tooltip_esc.replace("\n", "<br>")
    summary_style = "cursor:help;white-space:nowrap" if nowrap else "cursor:help"
    return (
        f'<details style="display:inline-block" title="{title_attr}">'
        f'<summary style="{summary_style}">{value_esc}</summary>'
        f'<div style="font-size:11px;font-weight:400;line-height:1.5;'
        f'white-space:normal;margin-top:4px;">{body_html}</div>'
        f'</details>'
    )


# How many hours INSIDE the refresh schedule (refresh_schedule.py: Sunday 22:00
# to Friday 17:00 ET, never 17:30-21:30) may pass without a new snapshot before
# the sidebar warns. Inside the schedule the Worker refreshes every 30 minutes,
# so 6 of those hours is a broken pipeline or a stale checkout. Measured against
# the raw age (until 2026-10-23), this warned every weekend and blamed "the
# hourly refresh" for a pause that is on purpose.
SNAPSHOT_STALE_WARN_HOURS = 6


def snapshot_stamp(as_of):
    """The snapshot's as_of as an aware datetime, or None if it can't be parsed.

    as_of is written as "YYYY-MM-DD HH:MM ET" (see save_data_snapshot), i.e.
    exchange-local wall clock with a literal suffix rather than an offset, so
    it needs localizing rather than fromisoformat."""
    if not as_of:
        return None
    try:
        text = str(as_of).replace(" ET", "").strip()
        naive = datetime.strptime(text, "%Y-%m-%d %H:%M")
        return naive.replace(tzinfo=ZoneInfo("America/New_York"))
    except Exception:
        return None


def snapshot_age_hours(as_of):
    """Hours since the snapshot's as_of, or None if it can't be parsed."""
    stamped = snapshot_stamp(as_of)
    if stamped is None:
        return None
    return (datetime.now(timezone.utc) - stamped).total_seconds() / 3600


def sentiment_flag_note(flag, as_of):
    """Plain-English note for a _validate_sentiment guard flag, or "" when the
    view passed clean. Shared by the Sentiment cell tooltip and the AI-review
    payload so the two can't drift apart."""
    if flag == "STALE":
        return f"[STALE: as_of {as_of} is older than {SENTIMENT_STALE_DAYS} days]"
    if flag == "STALE_QUARTER":
        return "[STALE_QUARTER: a confirmed earnings report exists that the news used didn't verifiably account for]"
    if flag == "NO_DATA":
        return "[NO_DATA: earnings, guidance and analyst coverage are all N/A]"
    if flag == "PARTIAL":
        return "[PARTIAL: only revenue/soft data — no EPS, guidance or analyst action; capped at Neutral]"
    if flag == "NO_EVIDENCE":
        return ("[NO HARD EVIDENCE: no current-quarter EPS, no guidance change and no analyst "
                "upgrade/downgrade were found. This is \"nothing solid was found\", not \"the "
                "picture is balanced\" — read the earnings/guidance/analyst lines above and judge "
                "for yourself]")
    return ""


# The deterministic guard _validate_sentiment applies on top of whatever the
# model wrote. Spelled out for the AI-review payload so the reader knows the
# displayed Sentiment isn't raw model output.
SENTIMENT_GUARD_RULES = f"""The label is forward-looking, decided by a fixed rule from the facts the model extracts:
guidance raised/lowered (15, outweighs everything), management's quoted outlook improving/
cautious (6), guidance above/below consensus as the news states it (3), or a named-firm
upgrade/downgrade (3) -- each decides on its own, opposite ones weigh against each other.
The quarter just reported weighs much less: with forward signals it only breaks a tie
(profit up/down >15% YoY, a beat/miss); with none, profit up >25% or down >20% YoY decides.
A deterministic guard then runs and can override it:
- View older than {SENTIMENT_STALE_DAYS} days -> Unknown (STALE)
- Earnings, guidance and analyst coverage all missing/N/A -> Unknown (NO_DATA)
- A confirmed earnings report the news didn't account for -> Unknown (STALE_QUARTER)
- Positive/Negative without hard evidence (no EPS figure, no guidance change, no
  analyst action) -> capped at Neutral (PARTIAL)
- Neutral with no hard evidence -> still Neutral, but labelled NO_EVIDENCE: it means
  nothing solid was found, NOT that the fundamental picture is balanced"""

AI_REVIEW_INSTRUCTION = (
    "Do a thorough analysis from an investment perspective, considering valuation, "
    "technicals, future guidance etc."
)

# Always included in the AI review payload's Metrics section, regardless of
# which columns are currently toggled visible in the watchlist table. The
# table's own default_hidden set (build_column_defs) exists to keep the
# table narrow -- "convenient to look at" -- which is a different goal from
# "what a thorough investment review needs", so a column toggled off the
# table to save space shouldn't silently vanish from every AI review too.
# Every key here already has a real entry in column_definitions(), so no
# glossary work is needed alongside this list.
AI_REVIEW_CORE_KEYS = [
    "ema200", "rsi14_daily", "rs_daily", "rs_monthly", "adx_weekly_14",
    "overhead_supply", "week52_high_age", "week52_high", "week52_low",
    "high_5y", "high_5y_distance", "rel_ret_1m_index", "rel_ret_6m_index",
]


def _fmt_ai_value(v):
    """Render a cell value for the payload: trim float noise, drop empties."""
    if v is None or v == "" or v == "—":
        return None
    if isinstance(v, float):
        if pd.isna(v):
            return None
        return f"{v:,.2f}".rstrip("0").rstrip(".")
    if isinstance(v, bool):
        return "Yes" if v else "No"
    return str(v)


def build_ai_review_payload(
    rows, *, market, settings, labels, visible_keys, label_by_key, definitions,
    export_value, expert_views, fundamentals, alert_hits, metric_labels, rule_by_id,
):
    """One markdown blob describing the selected tickers, for pasting into a chat.

    Per-ticker sections carry values, the signal breakdowns that are otherwise
    only reachable by hovering a cell, the alert rules that actually fired, and
    the stored Expert Take / Sentiment text. Everything that is identical across
    tickers -- column definitions and the rules governing Expert Take and
    Sentiment -- is hoisted into a single reference section at the end, so
    selecting five tickers doesn't repeat ~7KB of boilerplate five times.
    """
    show_expert = "expert_take" in visible_keys
    show_sentiment = "fundamentals" in visible_keys
    out = []

    # Metrics/definitions cover visible_keys PLUS the fixed AI_REVIEW_CORE_KEYS
    # set (see its docstring) -- order: visible columns first (matches what
    # you're already looking at in the table), then the core additions not
    # already covered.
    metric_keys = list(visible_keys) + [k for k in AI_REVIEW_CORE_KEYS if k not in visible_keys]
    # Metrics a triggered alert's own conditions reference (e.g. "Alpha
    # Leaders" testing ADX-M) aren't necessarily in metric_keys -- their live
    # values already appear inline in the "Triggered alerts" text below, but
    # without this they'd have no definition anywhere in the payload, and
    # the AI would be left guessing what e.g. "ADX-M[32.5]" even measures.
    referenced_alert_metrics = []

    if len(rows) == 1:
        r = rows[0]
        who = f"{r.get('company_name') or r['ticker']} ({r['ticker']})"
    else:
        who = f"the following {len(rows)} companies: " + ", ".join(
            f"{r.get('company_name') or r['ticker']} ({r['ticker']})" for r in rows
        )
    out.append(f"Included data captures metrics for {who}. {AI_REVIEW_INSTRUCTION}\n")

    out.append("# Ticker data")
    for r in rows:
        t = r["ticker"]
        out.append(f"\n## {t} — {r.get('company_name') or t}")
        meta = [f"Market: {market}"]
        if r.get("last_close") is not None:
            meta.append(f"Last close: {_fmt_ai_value(r['last_close'])}")
        if r.get("data_end"):
            meta.append(f"Price data through: {r['data_end']}")
        out.append(" · ".join(meta))

        out.append("\n### Metrics")
        for k in metric_keys:
            val = _fmt_ai_value(export_value(r, k))
            if val is not None:
                out.append(f"- **{label_by_key[k]}**: {val}")

        breakdowns = []
        if "trend" in visible_keys:
            breakdowns.append(("Trend", trend_tooltip(r, labels)))
        if "ta_rules" in visible_keys:
            breakdowns.append(("TA Rules", ta_rules_tooltip(r)))
        if "volume_trend" in visible_keys:
            breakdowns.append(("Vol Trend", vol_trend_tooltip(r, settings)))
        if "tech_uptrend_label" in visible_keys:
            breakdowns.append(("Tech Uptrend", tech_uptrend_tooltip(r, settings, labels)))
        if breakdowns:
            out.append("\n### Signal breakdowns")
            for name, text in breakdowns:
                out.append(f"\n**{name}**\n{text}")

        hits = alert_hits.get(t) or []
        if hits:
            out.append("\n### Triggered alerts")
            for p in hits:
                out.append(f"\n**{p['rule_name'] or '(unnamed)'}**")
                out.append(describe_chain_with_values(
                    p["row"], p["conditions"], metric_labels, rule_by_id))
                for mkey in _metrics_used_in_conditions(p["conditions"]):
                    if mkey not in referenced_alert_metrics:
                        referenced_alert_metrics.append(mkey)

        if show_expert:
            v = expert_views.get(t) or {}
            take = expert_take_for_row(r, v)
            out.append("\n### Expert Take")
            # The live verdict, the same one the table shows and filters on.
            out.append(f"Verdict: {take['label']} — decided by the columns: {'; '.join(take['reasons'])}")
            if take["news_noted"]:
                risk = take["news_risk"]
                out.append(f"News FYI (does not change the verdict): {risk['category']} ({risk['date']}): {risk['quote']}")
            if is_pending_view(v) or not v:
                out.append("No AI write-up stored -- the last generation failed or has not run.")
            else:
                if v.get("headline"):
                    out.append(f"- Headline: {v['headline']}")
                for fld in ("technical_summary", "catalyst_summary", "actionable_take"):
                    if v.get(fld):
                        out.append(f"- {fld.replace('_', ' ').title()}: {v[fld]}")
                out.append(f"(write-up by {v.get('model_used', '?')}, as of {v.get('as_of', '?')}"
                           + (f", written for {v['verdict']}" if v.get("verdict") and v["verdict"] != take["verdict"] else "")
                           + ")")

        if show_sentiment:
            v = fundamentals.get(t) or {}
            # The row's label (sentiment_for_row): the export's Curr Result / Curr Mgmt plus the AI view's hard
            # events, or the guarded AI value -- the same as the table's cell.
            _sd = r.get("sentiment_detail") or sentiment_for_row(r, v)
            sentiment, flag = _sd["label"], _sd["flag"]
            out.append("\n### Sentiment")
            out.append(f"Sentiment: {sentiment}" + (f" ({flag})" if flag else "")
                       + (" -- from the Stage export's results and management words plus the AI's guidance, outlook, "
                          "consensus, analyst and beat/miss signals" if _sd["basis"] == "export" else ""))
            note = sentiment_flag_note(flag, v.get("as_of", "unknown"))
            if note:
                out.append(note)
            if _sd["drivers"]:
                out.append(f"- Decided by: {'; '.join(_sd['drivers'])}")
            if _sd["trend"]:
                out.append(f"- Vs last quarter (not counted): {'; '.join(_sd['trend'])}")
            if _sd.get("not_counted"):
                out.append(f"- Found but not counted: {'; '.join(_sd['not_counted'])}")
            for lbl, fld in (("Earnings", "earnings_summary"), ("Guidance", "future_guidance"),
                             ("Management outlook", "outlook_quote"),
                             ("Analyst Coverage", "analyst_coverage"), ("Reasoning", "reasoning")):
                if fld == "reasoning" and reasoning_note(_sd):
                    lbl = f"Reasoning ({reasoning_note(_sd)})"
                if v.get(fld):
                    val = f"{v['outlook_tone']} — {v[fld]}" if fld == "outlook_quote" and v.get("outlook_tone") else v[fld]
                    out.append(f"- {lbl}: {val}")
            if v.get("as_of"):
                out.append(f"(model: {v.get('model_used', '?')}, as of {v['as_of']})")

    out.append("\n\n# Reference — how to read the above")
    out.append("\n## Column definitions")
    definition_keys = metric_keys + [k for k in referenced_alert_metrics if k not in metric_keys]
    for k in definition_keys:
        lbl = label_by_key.get(k)
        if not lbl:
            continue
        d = definitions.get(lbl)
        if d:
            out.append(f"- **{lbl}**: {d}")
    if show_expert:
        out.append('\n## How "Expert Take" is decided')
        out.append(VERDICT_RULES)
        out.append("")
        out.append(NEWS_RISK_RULES)
    if show_sentiment:
        out.append('\n## How "Sentiment" is decided')
        out.append("An LLM reads recent earnings/guidance/analyst news and returns "
                   "Positive / Neutral / Negative / Unknown.\n")
        out.append(SENTIMENT_GUARD_RULES)

    return "\n".join(out)


def _escape_markdown_dollars(text):
    """Escape `$` so st.markdown doesn't render $...$ spans as LaTeX. Leaves an
    already-escaped `\\$` alone."""
    return re.sub(r"(?<!\\)\$", r"\\$", str(text))



def _rule_references(rule_id, rules):
    """Names of what refers to alert `rule_id` through a {"type": "rule"}
    condition: other alert rules, and the saved custom filters of a tab
    ("<tab> custom filter"). Shown before a rule is deleted."""
    refs = [f"rule \"{r.get('name') or '(unnamed)'}\"" for r in rules
            if r.get("id") != rule_id
            and any(c.get("type") == "rule" and c.get("rule_id") == rule_id
                    for c in flatten_conditions(r.get("conditions") or []))]
    try:
        registry = load_markets_registry()
        for mkt, conds in load_custom_filters().items():
            if any(c.get("type") == "rule" and c.get("rule_id") == rule_id
                   for c in flatten_conditions(conds or [])):
                refs.append(f"the {registry.get(mkt, {}).get('label', mkt)} custom filter")
    except Exception:   # a filters file that cannot be read only loses this hint
        pass
    return refs

def _price_fmt(v):
    """Price-denominated cells: 2 decimals under 100, 1 under 1,000, whole numbers above.

    These were all whole numbers ("{:,.0f}"), which hid the relationships the
    row colouring depicts on low-priced tickers -- a last of 8.9 vs a 10 WEMA of
    8.7 both read "9", a last of 10.7 vs a VStop of 10.6 both "11". Since 2026-11-22
    price levels are stored to at least 2 decimals (`stock_data.round_price`) and the
    below/cross flags use unrounded values, so under 100 a close of 5.02 under a 200-day
    SMA of 5.04 must not read "5.0" against "5.0" while the cell is coloured red."""
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return "—"
    if abs(v) < 100:
        return f"{v:,.2f}"
    return f"{v:,.1f}" if abs(v) < 1000 else f"{v:,.0f}"


def price_cols(ema_labels):
    """Price-denominated columns -- formatted by _price_fmt (2 decimals under 100,
    1 under 1,000, whole numbers above)."""
    return ["Last", ema_labels["w_fast"], ema_labels["w_mid"], ema_labels["w_slow"],
            ema_labels["d_fast"], ema_labels["d_mid"], ema_labels["d_slow"],
            "VStop-W", "VStop-W (14)", "52W High", "52W Low", "5Y High",
            # The analyst targets (2026-12-09) are prices in the stock's own currency, like Last.
            "Target Avg", "Target Median", "Target Min", "Target Max"]


def ratio_cols():
    """Oscillator/ratio columns -- kept at 1 decimal (whole numbers would
    lose meaningful resolution for RSI/RS reads)."""
    return ["RSI-D", "RSI-W", "RSI-M", "RSI-M (12)", "ADX-W", "ADX-M",
            "RS-D", "RS-W", "RS-M", "P/E (TTM)", "P/E (Fwd)", "P/B", "EV/EBITDA", "P/Cashflow"]


VOLUME_COLS = ["Vol 10D", "Vol 20D", "Vol 100D"]
PCT_COLS = ["% Chg", "Qtr Profit Growth %", "Qtr EPS Growth %", "Qtr Revenue Growth %", "ROE %", "ROCE %",
            "PAT Growth TTM %", "Revenue Growth TTM %", "Target Upside %", "S2 Return %"]
PERF_PCT_COLS = ["Perf 1W %", "Perf YTD %", "Perf 1M %", "Perf 3M %", "Perf 6M %", "Perf 1Y %", "Perf 3Y %"]
# Signed like PERF_PCT_COLS (+ = ahead of the benchmark) but kept at 1
# decimal, not 0: these are scan inputs tested against thresholds as tight
# as ">= 1", where PERF_PCT_COLS' whole-number rounding would render a 0.4
# and a 1.4 identically.
REL_PCT_COLS = ["1D Ret vs Index", "1W Ret vs Index", "1M Ret vs Index", "6M Ret vs Index"]
# Unsigned percentages -- always >= 0, so formatted WITHOUT a sign prefix.
# PCT_COLS' "+12.5%" would read as 12.5% ABOVE the high for the distances,
# the exact opposite of what they mean, and a signed share-of-volume makes
# no sense either.
DIST_PCT_COLS = ["26WH Distance", "52WH Distance", "Overhead Supply", "5Y High Distance", "Delivery %"]
# One decimal, no unit: the TheWrap export's RS percentile (0-100).
ONE_DECIMAL_COLS = ["Wrap RS Rank"]
# A count of trading days, not a price or a ratio -- whole numbers only.
COUNT_COLS = ["Breakout Window", "52W High Age", "Stage Weeks", "S2 Weeks", "Scan Count", "Strength Scans", "Analysts",
              "Wrap Match Count", "Wrap Extra Count", "Wrap Warning Count", "Days Flagged"]
# Stored as a raw ratio (e.g. 0.85), unlike PCT_COLS' ROE %/ROCE % which are
# pre-multiplied by 100 at computation time (stock_data.py) -- formatted here
# with Python's native "%" presentation type so the display multiplies by
# 100 without touching the underlying stored value (any future alert/filter
# threshold against cfo_op_5yr, e.g. ">= 1", stays meaningful in that scale).
RATIO_PCT_COLS = ["CFO/OP 5Y"]

# Column keys considered "fundamental" (company financials/valuation, as
# opposed to technical/price-derived) -- hideable as a group via the
# "Show fundamental columns" toggle, independent of the per-column picker.
FUNDAMENTAL_COLUMN_KEYS = {"fundamentals", "qtr_profit_growth", "qtr_eps_growth", "qtr_revenue_growth", "ttm_profit_growth", "ttm_revenue_growth", "trailing_pe", "forward_pe", "pb_ratio", "ev_ebitda", "p_cashflow", "reported_qtr", "roe", "cfo_op_5yr", "roce"}


LINK_COLUMN_CONFIG = {
    "Ticker": st.column_config.LinkColumn(
        "Ticker", display_text=r"https://www\.tradingview\.com/chart/\?symbol=(.*)",
        pinned=True,
    ),
}

STICKY_TH_STYLE = (
    # top:60px (not 0) -- Streamlit's own app toolbar/header chrome occupies
    # the top 60px of the viewport and sits at a far higher z-index than
    # anything in page content can reach, so a sticky element at top:0 gets
    # visually painted over by it (confirmed by rendering the app in a real
    # browser and screenshotting: the header was there geometrically at
    # top:0, "visible" per the DOM, but invisible on screen). Sticking 60px
    # down clears Streamlit's own chrome instead of hiding underneath it.
    "position:sticky;top:60px;z-index:2;"
    "background-color:var(--background-color, #ffffff);"
    "box-shadow:0 1px 0 rgba(128,128,128,0.4);"
    "text-align:left;padding:6px 10px;font-size:13px;"
)

# The Ticker column (always first, since the index is hidden) is additionally
# pinned horizontally so it stays visible while scrolling right through the
# wide table. The header's Ticker cell sticks on BOTH axes at once (it's the
# top-left corner), so it needs its own variant layered over the header row
# variant above, with a higher z-index since it overlaps both the sticky
# header row and the sticky Ticker column. Body-cell Ticker entries only need
# the left axis. Both get a right-edge box-shadow so the column reads as
# visually separate from whatever's scrolled underneath it.
STICKY_TH_CORNER_STYLE = (
    "position:sticky;top:60px;left:0;z-index:3;"
    "background-color:var(--background-color, #ffffff);"
    "box-shadow:0 1px 0 rgba(128,128,128,0.4), 2px 0 2px -1px rgba(128,128,128,0.3);"
    "text-align:left;padding:6px 10px;font-size:13px;"
)
STICKY_TD_TICKER_STYLE = (
    "position:sticky;left:0;z-index:1;"
    "background-color:var(--background-color, #ffffff);"
    "box-shadow:2px 0 2px -1px rgba(128,128,128,0.3);"
)


def sticky_header_html(styler):
    """Renders a pandas Styler as an HTML table with a sticky header AND a
    sticky (horizontally pinned) Ticker column, embedded directly in the page
    (no nested scroll box -- the browser's normal page scroll handles it).

    Streamlit's markdown/HTML renderer strips <style> tags outright (along
    with <pre>/<script>/<textarea>) even with unsafe_allow_html=True -- this
    is a fixed list in its own markdown parser, confirmed in Streamlit's
    frontend source, not a guess. That's why a <style>-block-based sticky
    header (via Styler.set_table_styles()) silently does nothing. Inline
    style="..." *attributes* are a different thing and are NOT stripped, so
    all sticky CSS here (header row AND Ticker column) is injected directly
    onto each <th>/<td> tag via regex instead of via a <style> block.

    Since the index is hidden, the Ticker column is always the first cell of
    every row -- <th> in the header row, <td> in every body row -- so
    "first cell in this row" is a reliable, order-based way to target it
    without needing to know pandas' generated column id/class names."""
    html = styler.to_html(escape=False)
    html = re.sub(r"<th\b", f'<th style="{STICKY_TH_STYLE}"', html)
    # The very first <th> emitted (Ticker's header cell) additionally sticks
    # left -- swap it for the corner variant. count=1 targets only that one.
    html = re.sub(re.escape(f'<th style="{STICKY_TH_STYLE}"'), f'<th style="{STICKY_TH_CORNER_STYLE}"', html, count=1)

    def _stick_first_td(row_match):
        return re.sub(r"<td\b", f'<td style="{STICKY_TD_TICKER_STYLE}"', row_match.group(0), count=1)

    return re.sub(r"<tr\b.*?</tr>", _stick_first_td, html, flags=re.DOTALL)


def get_all_filterable_metrics(settings, custom_columns=None):
    """Built-in metrics (stock_data.get_filterable_metrics) PLUS any
    enabled user-defined custom columns, as one label->key dict -- used
    everywhere the custom filter builder and alert condition builder pick
    a metric, so a custom column becomes usable in filters/alerts the
    moment it's created, with zero special-casing at those call sites."""
    metrics = dict(get_filterable_metrics(settings))
    for col in (custom_columns if custom_columns is not None else load_custom_columns()):
        # A name equal to a built-in label would overwrite that metric's key, so
        # every rule and filter on it silently read the custom column instead.
        # The manager refuses such names, but custom_columns.json can be edited
        # (or pushed) by hand; the built-in wins and the manager flags the clash.
        if col.get("enabled", True) and col["name"] not in metrics:
            metrics[col["name"]] = column_key(col)
    return metrics


def custom_column_tooltips(custom_columns=None):
    """label -> tooltip text for custom columns, merged into
    column_definitions()'s dict so the header info-icon works for these
    too -- just shows the formula, since that's the whole definition."""
    tooltips = {}
    for col in (custom_columns if custom_columns is not None else load_custom_columns()):
        if col.get("enabled", True):
            tooltips[col["name"]] = f"Custom column. Formula: {col.get('formula', '')}"
    return tooltips


def metric_definitions(settings, labels, custom_columns=None):
    """metric field key -> definition, for the surfaces that pick a METRIC
    (the condition builders, the sidebar glossary) rather than a table
    column.

    column_definitions() is keyed by COLUMN LABEL, and several metrics carry
    a different label in each place -- "Last Close" vs "Last", "10 WEMA" vs
    labels["w_fast"] -- so this bridges through build_column_defs' key->label
    map instead of matching label strings, which would silently lose those
    metrics and break again on any future label rename.

    A metric with no definition is simply ABSENT from the result; callers
    must render nothing for it rather than treat it as an error."""
    col_defs = column_definitions(settings, labels)
    _, label_by_key, *_ = build_column_defs(labels, custom_columns)
    out = {key: col_defs[lbl] for key, lbl in label_by_key.items() if lbl in col_defs}

    # Second pass by metric label, for metrics whose FIELD KEY differs from
    # the column key backing them -- "Tech Uptrend" is the metric tech_uptrend
    # but the column tech_uptrend_label, and "VStop Weeks Ago" is
    # vstop_weekly_weeks_since_change vs the column vstop_change. Both already
    # have definitions; keying only on the column key silently dropped them.
    for label, key in get_all_filterable_metrics(settings, custom_columns).items():
        if key not in out and label in col_defs:
            out[key] = col_defs[label]

    # Ticker/Last are mandatory columns and so aren't in build_column_defs,
    # but last_close IS a filterable metric -- map it explicitly.
    if col_defs.get("Last"):
        out.setdefault("last_close", col_defs["Last"])
    for col in (custom_columns if custom_columns is not None else load_custom_columns()):
        if col.get("enabled", True):
            out[column_key(col)] = f"Custom column. Formula: {col.get('formula', '')}"
    return {k: v for k, v in out.items() if v}


def add_header_tooltips(html_str, definitions):
    """Appends a small 'ⓘ' info icon next to each column header found in
    `definitions`. Same <details>/<summary> technique as with_tooltip (see
    its docstring): a native title= gives a hover tooltip on desktop, and
    the <details> disclosure makes it tappable on mobile/touch, where hover
    never fires -- a plain hover-only <span title=...> (the previous
    approach) worked on desktop but had no way to reveal itself on a phone,
    which is what made the icon look "broken" there. Newlines are encoded
    as &#10; in the title attribute for the same reason as with_tooltip:
    a literal blank line inside raw HTML can trick Streamlit's/CommonMark's
    HTML-block parser into ending the block early and dumping the rest as
    visible text."""
    def _inject(m):
        opening, label, closing = m.group(1), m.group(2), m.group(3)
        definition = definitions.get(label.strip())
        if not definition:
            return m.group(0)
        def_esc = html.escape(definition)
        title_attr = def_esc.replace("\n", "&#10;")
        body_html = def_esc.replace("\n", "<br>")
        icon = (
            f' <details style="display:inline-block;vertical-align:middle" title="{title_attr}">'
            f'<summary style="cursor:help;opacity:0.55;font-size:11px;">ⓘ</summary>'
            f'<div style="font-size:11px;font-weight:400;line-height:1.5;'
            f'white-space:normal;max-width:260px;margin-top:2px;">{body_html}</div>'
            f'</details>'
        )
        return f"{opening}{label}{icon}{closing}"
    return re.sub(r"(<th\b[^>]*>)([^<]*)(</th>)", _inject, html_str)


# ---------- Settings dialog ----------


@st.dialog("Settings")
def settings_dialog():
    settings = load_settings()
    st.caption(
        "Every parameter used to calculate metrics in this app, editable here. "
        "Save applies immediately on your next Refresh Data."
    )

    st.markdown("**Weekly EMA periods** (fast / medium / slow)")
    w1, w2, w3 = st.columns(3)
    ema_w_fast = w1.number_input("1. Weekly EMA fast", min_value=1, step=1, value=int(settings["ema_weekly"][0]), key="set_ema_w_fast")
    ema_w_mid = w2.number_input("2. Weekly EMA medium", min_value=1, step=1, value=int(settings["ema_weekly"][1]), key="set_ema_w_mid")
    ema_w_slow = w3.number_input("3. Weekly EMA slow", min_value=1, step=1, value=int(settings["ema_weekly"][2]), key="set_ema_w_slow")

    st.markdown("**Daily SMA periods** (fast / medium / slow)")
    d1, d2, d3 = st.columns(3)
    ema_d_fast = d1.number_input("4. Daily SMA fast", min_value=1, step=1, value=int(settings["ema_daily"][0]), key="set_ema_d_fast")
    ema_d_mid = d2.number_input("5. Daily SMA medium", min_value=1, step=1, value=int(settings["ema_daily"][1]), key="set_ema_d_mid")
    ema_d_slow = d3.number_input("6. Daily SMA slow", min_value=1, step=1, value=int(settings["ema_daily"][2]), key="set_ema_d_slow")

    st.markdown("**RSI**")
    rsi_period = st.number_input("7. RSI period", min_value=2, step=1, value=int(settings["rsi_period"]), key="set_rsi_period")

    st.markdown("**Mansfield RS lookback (bars)**")
    r1, r2, r3 = st.columns(3)
    rs_daily = r1.number_input("8. RS lookback — daily", min_value=1, step=1, value=int(settings["rs_lookback_daily"]), key="set_rs_daily")
    rs_weekly = r2.number_input("9. RS lookback — weekly", min_value=1, step=1, value=int(settings["rs_lookback_weekly"]), key="set_rs_weekly")
    rs_monthly = r3.number_input("10. RS lookback — monthly", min_value=1, step=1, value=int(settings["rs_lookback_monthly"]), key="set_rs_monthly")

    st.markdown("**Weekly VStop (Volatility Stop)**")
    v1, v2 = st.columns(2)
    vstop_length = v1.number_input("11. VStop length", min_value=2, step=1, value=int(settings["vstop_length"]), key="set_vstop_length")
    vstop_factor = v2.number_input("12. VStop ATR factor", min_value=0.1, step=0.1, format="%.1f", value=float(settings["vstop_factor"]), key="set_vstop_factor")
    vstop_include_incomplete = st.checkbox(
        "Include the in-progress (partial) week in VStop — matches TradingView's live value",
        value=bool(settings.get("vstop_include_incomplete_week", True)),
        key="set_vstop_include_incomplete",
        help=("ON (default): the current, not-yet-closed week is included, so VStop-W matches "
              "TradingView's Volatility Stop at any point during the week. OFF: only fully completed "
              "weekly bars are used, which avoids a false stop flip from a partial Friday bar but "
              "makes VStop-W lag TradingView by one week until Friday's close."),
    )
    _vstop_mode_labels = {"tv": "TradingView exact (default)", "app": "Legacy (app)"}
    vstop_mode = st.radio(
        "13. VStop engine",
        options=["tv", "app"],
        index=0 if settings.get("vstop_mode", "tv") != "app" else 1,
        key="set_vstop_mode",
        format_func=lambda m: _vstop_mode_labels[m],
        help=("TV (default): exact port of TradingView's built-in Volatility Stop (Source=close, "
              "using the length/factor above). The stop anchors to the running close max/min since "
              "the last stop-and-reverse flip, so it keeps ratcheting with the trend exactly like "
              "TradingView. Legacy: the app's older close-anchored Wilder stop."),
    )

    st.markdown("**Watchlists**")
    st.caption(
        "Each watchlist's display label and fallback benchmark (used only for a ticker whose index can't be "
        "detected), plus adding a new watchlist. Renaming a "
        "label is always safe (nothing else changes). Deleting an existing watchlist isn't available "
        "here by design -- it's a deliberate, code-level-only action, not a clickable button."
    )
    from stock_data import load_markets_registry, save_markets_registry, add_watchlist

    markets_registry = load_markets_registry()
    for mkey, minfo in list(markets_registry.items()):
        mc1, mc2, mc3 = st.columns([2, 2, 1])
        new_mlabel = mc1.text_input(f"Label ({mkey})", value=minfo["label"], key=f"mkt_label_{mkey}")
        new_mbench = mc2.text_input(f"Fallback benchmark ({mkey})", value=minfo["benchmark"], key=f"mkt_bench_{mkey}",
                                    help="Used only for a ticker whose index can't be detected. Every US or India ticker is measured against its own index (S&P 500 → SPY, Nifty 500 → ^CRSLDX), whatever this says.")
        mc3.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
        if mc3.button("Save", key=f"mkt_save_{mkey}"):
            changed = False
            label_err = ""
            if new_mlabel.strip() and new_mlabel.strip() != minfo["label"]:
                label_err = watchlist_label_error(new_mlabel, markets_registry, own_key=mkey)
                if label_err:
                    st.error(label_err)
                else:
                    markets_registry[mkey]["label"] = new_mlabel.strip()
                    changed = True
            # A rejected label blocks the whole save: saving just the benchmark
            # would st.rerun() and wipe the error before it could be read.
            if not label_err and new_mbench.strip() and new_mbench.strip() != minfo["benchmark"]:
                markets_registry[mkey]["benchmark"] = new_mbench.strip()
                changed = True
            if changed:
                save_markets_registry(markets_registry)
                gh_token, gh_repo, gh_branch = get_data_repo_config(getattr(st, "secrets", None))
                # Queued, not drawn: the rerun closes this dialog (see _queue_flash).
                _queue_flash("sidebar", "success", f"Saved changes to {mkey}.")
                if gh_token and gh_repo:
                    with st.spinner("Pushing rename to GitHub..."):
                        ok, msg = push_all_config(gh_token, gh_repo, gh_branch, filenames=["markets.json"], message=f"Rename watchlist {mkey}")
                        if not ok:
                            _queue_flash("sidebar", "error", f"Failed to push to GitHub: {msg}")
                st.rerun()
            elif not label_err:
                st.info("No changes detected.")

    st.markdown("➕ **Add Watchlist**")
    aw1, aw2, aw3 = st.columns([2, 2, 1])
    new_wl_label = aw1.text_input("Label", key="new_watchlist_label", placeholder="e.g. UK Watchlist")
    new_wl_bench = aw2.text_input("Fallback benchmark", key="new_watchlist_bench", placeholder="e.g. ^FTSE",
                                  help="Used only for a ticker whose index can't be detected. Every US or India ticker is measured against its own index (S&P 500 → SPY, Nifty 500 → ^CRSLDX), whatever this says.")
    aw3.markdown("<div style='height:28px'></div>", unsafe_allow_html=True)
    if aw3.button("Add", key="add_watchlist_btn"):
        if not new_wl_label.strip() or not new_wl_bench.strip():
            st.error("Both a label and a fallback benchmark are required.")
        elif watchlist_label_error(new_wl_label, markets_registry):
            st.error(watchlist_label_error(new_wl_label, markets_registry))
        else:
            add_watchlist(new_wl_label.strip(), new_wl_bench.strip())
            _queue_flash("sidebar", "success", f"Added \"{new_wl_label.strip()}\".")
            gh_token, gh_repo, gh_branch = get_data_repo_config(getattr(st, "secrets", None))
            if gh_token and gh_repo:
                with st.spinner("Pushing new watchlist to GitHub..."):
                    ok, msg = push_all_config(gh_token, gh_repo, gh_branch, filenames=["markets.json", "watchlist.json", "custom_filters.json"], message=f"Add watchlist {new_wl_label.strip()}")
                    if not ok:
                        _queue_flash("sidebar", "error", f"Failed to push to GitHub: {msg}")
            st.rerun()

    st.markdown("**Trend column** (Strong Uptrend / Uptrend / Mixed / Downtrend / Strong Downtrend)")
    st.caption(
        "Uptrend requires ALL of: price above slow WEMA, the WEMA's own slope rising, fast WEMA above "
        "slow WEMA (e.g. 10 WEMA > 40 WEMA), and Mansfield RS positive (when available) — no partial "
        "credit. Downtrend requires all four bearish; anything in between is Mixed. A condition inside "
        "its neutral band (17a-17c) doesn't vote, and Uptrend/Downtrend still need 3 votes. "
        "\"Strong\" additionally needs BOTH of the two thresholds below — parameters here only affect "
        "this column, independent of Vol Trend or Tech Uptrend."
    )
    tr1, tr2, tr3 = st.columns(3)
    trend_slope_lookback = tr1.number_input(
        "15. MA slope lookback (weeks)", min_value=2, step=1,
        value=int(settings.get("trend_slope_lookback", 3)), key="set_trend_slope",
        help="Width of the regression window (in weeks) used to judge whether the slow WEMA is "
        "currently rising or falling. Shorter = catches recent rollovers faster (can be "
        "noisier); longer = smoother but slower to detect a real trend change.",
    )
    trend_near_pct = tr2.number_input(
        "16. \"Strong\": within % of 52W high/low", min_value=0.0, max_value=1.0, step=0.01, format="%.2f",
        value=float(settings.get("trend_near_high_low_pct", 0.10)), key="set_trend_near_pct",
        help="\"Strong\" requires price within this fraction of its 52-week high (uptrend) or low "
             "(downtrend). Default 0.10 = within 10%. This column's own parameter, separate from "
             "Vol Trend/Tech Uptrend's ratios below.",
    )
    trend_vol_ratio = tr3.number_input(
        "17. \"Strong\": min 10D ÷ 100D vol ratio", min_value=0.0, step=0.1, format="%.2f",
        value=float(settings.get("trend_volume_ratio", 1.0)), key="set_trend_vol_ratio",
        help="\"Strong\" also requires the 10-day median daily volume ≥ this many times the 100-day "
             "median. Default 1.0 = just needs to be higher, no minimum multiple. This column's own "
             "parameter, separate from Vol Trend's and Tech Uptrend's ratios.",
    )
    tb1, tb2, tb3 = st.columns(3)
    trend_rs_neutral = tb1.number_input(
        "17a. Neutral band: RS within ±", min_value=0.0, step=0.5, format="%.1f",
        value=float(settings.get("trend_rs_neutral", 1.0)), key="set_trend_rs_neutral",
        help="A weekly RS this close to 0 doesn't vote for or against a trend. 0 turns the band off.",
    )
    trend_ma_neutral_pct = tb2.number_input(
        "17b. Neutral band: 10W within % of 40W", min_value=0.0, step=0.1, format="%.2f",
        value=float(settings.get("trend_ma_neutral_pct", 0.5)), key="set_trend_ma_neutral",
        help="Fast and slow WEMAs this close together don't vote on alignment. 0 turns the band off.",
    )
    trend_slope_neutral_pct = tb3.number_input(
        "17c. Neutral band: 40W slope within %/week", min_value=0.0, step=0.01, format="%.2f",
        value=float(settings.get("trend_slope_neutral_pct", 0.05)), key="set_trend_slope_neutral",
        help="A slow WEMA moving less than this % of its value per week counts as flat and doesn't vote. "
             "0 turns the band off.",
    )

    st.markdown("**Vol Trend column** (Exploding / In-line / Declining)")
    vt1, vt2 = st.columns(2)
    volume_explode_ratio = vt1.number_input(
        "18. 'Exploding' ratio (10D ÷ 100D median ≥)", min_value=1.0, step=0.1, format="%.2f",
        value=float(settings.get("volume_explode_ratio", 1.4)), key="set_vol_explode",
        help="Vol Trend shows 'Exploding' when the 10-day median daily volume is at least this many times "
             "the 100-day median. Independent of Trend's and Tech Uptrend's volume ratios above/below.",
    )
    volume_decline_ratio = vt2.number_input(
        "19. 'Declining' ratio (10D ÷ 100D median ≤)", min_value=0.0, step=0.1, format="%.2f",
        value=float(settings.get("volume_decline_ratio", 0.7)), key="set_vol_decline",
        help="Vol Trend shows 'Declining' when the 10-day median daily volume is at or below this fraction of the 100-day median.",
    )

    st.markdown("**Tech Uptrend column** (boolean)")
    tu1, tu2 = st.columns(2)
    tech_uptrend_min_vstop_weeks = tu1.number_input(
        "20. Min weeks held above VStop", min_value=0, step=1,
        value=int(settings.get("tech_uptrend_min_vstop_weeks", 3)), key="set_tech_min_weeks",
        help="Tech Uptrend requires the weekly VStop to have been in an uptrend for MORE than this "
             "many weeks (in addition to close > VStop, close > slow WEMA, and the volume ratio below).",
    )
    tech_uptrend_vol_ratio = tu2.number_input(
        "21. Min 10D ÷ 100D median vol ratio", min_value=0.0, step=0.1, format="%.2f",
        value=float(settings.get("tech_uptrend_volume_ratio", 0.3)), key="set_tech_vol_ratio",
        help="Tech Uptrend also requires the 10-day median daily volume above this many times the "
             "100-day median. Default 0.3: it asks whether volume has dried up, not whether it is "
             "surging. This column's own parameter, independent of Vol Trend's ratios.",
    )

    st.markdown("**TA Rules column** (weekly EMA flowchart)")
    st.caption(
        "Judged on the last completed weekly close. Converging WEMAs → support/resistance decide "
        "(Exit / Bullish Signal / Wait/Watch); otherwise the slow, mid and fast WEMAs decide "
        "(Exit / Be Cautious / Momentum Fading / Maintain/Add)."
    )
    ta1, ta2, ta3 = st.columns(3)
    ta_converge_pct = ta1.number_input(
        "22. Converging: WEMA spread ≤ %", min_value=0.1, step=0.5, format="%.1f",
        value=float(settings.get("ta_converge_pct", 3.0)), key="set_ta_converge",
        help="The EMAs count as converging when the gap between the highest and lowest of the three "
             "WEMAs is at most this % of the slow WEMA.",
    )
    ta_break_pct = ta2.number_input(
        "23. Broken: close past line by %", min_value=0.0, step=0.5, format="%.1f",
        value=float(settings.get("ta_break_pct", 3.0)), key="set_ta_break",
        help="A WEMA, support or resistance only counts as broken when the weekly close is more than "
             "this % beyond it. 0 = any close past the line.",
    )
    ta_sr_lookback = ta3.number_input(
        "24. S/R lookback (weeks)", min_value=20, step=4,
        value=int(settings.get("ta_sr_lookback_weeks", 156)), key="set_ta_sr_lookback",
        help="How many weeks back support/resistance turning points are searched for. 156 = 3 years.",
    )
    ta4, ta5, ta6 = st.columns(3)
    ta_sr_pivot = ta4.number_input(
        "25. Turning point: extreme of ± weeks", min_value=1, step=1,
        value=int(settings.get("ta_sr_pivot_weeks", 3)), key="set_ta_sr_pivot",
        help="A week's high (low) is a turning point only if it is the highest (lowest) of this many "
             "weeks either side. Also means a turning point is confirmed only this many weeks later.",
    )
    ta_sr_reaction = ta5.number_input(
        "26. Turning point: move away ≥ %", min_value=0.0, step=1.0, format="%.1f",
        value=float(settings.get("ta_sr_reaction_pct", 8.0)), key="set_ta_sr_reaction",
        help="After the turning point price must retreat (from a high) or rebound (from a low) by at "
             "least this %, within the window on the right. Filters out sideways wiggles.",
    )
    ta_sr_reaction_weeks = ta6.number_input(
        "27. ...within weeks", min_value=1, step=1,
        value=int(settings.get("ta_sr_reaction_weeks", 8)), key="set_ta_sr_reaction_weeks",
        help="The window the move away has to happen in.",
    )
    ta7, ta8, ta9 = st.columns(3)
    ta_sr_zone = ta7.number_input(
        "28. Zone width %", min_value=0.1, step=0.5, format="%.1f",
        value=float(settings.get("ta_sr_zone_pct", 3.0)), key="set_ta_sr_zone",
        help="Turning points within this % of each other are the same level. Highs and lows both "
             "count, so a broken ceiling that later holds as a floor is one level.",
    )
    ta_sr_touches = ta8.number_input(
        "29. Min touches per zone", min_value=1, step=1,
        value=int(settings.get("ta_sr_min_touches", 2)), key="set_ta_sr_touches",
        help="A zone is support/resistance only with at least this many turning points in it.",
    )
    ta_sr_recent = ta9.number_input(
        "30. Break must be within weeks", min_value=1, step=1,
        value=int(settings.get("ta_sr_recent_weeks", 13)), key="set_ta_sr_recent",
        help="A zone counts as broken only if a weekly close was on its other side within this many "
             "weeks. Stops a level broken years ago from reading as \"broken support\" today.",
    )

    st.markdown("**Ticker Notes**")
    note_dropdown_options = st.text_input(
        "31. Dropdown Options (comma-separated)",
        value=settings.get("note_dropdown_options", ""),
        key="set_note_opts",
        help="If provided, the Ticker Notes field in the sidebar will become a dropdown menu with these specific values (along with a 'Custom...' option for free text)."
    )

    st.markdown("**Sentiment column**")
    st.caption("Decided mainly by guidance, management's quoted outlook, guidance vs consensus and named-firm "
               "analyst actions. "
               "These settings say how much the reported quarter's profit (EPS, else PAT) counts. "
               "They apply from the next Sentiment run.")
    sentiment_profit_yoy = st.number_input(
        "32. Profit change that tips a balance (YoY %, more than, either way)",
        min_value=1.0, step=1.0, format="%.0f",
        value=float(settings.get("sentiment_profit_yoy_pct", 15.0)), key="set_sentiment_profit_yoy",
        help="When forward signals balance out (say guidance above consensus and a downgrade), profit up or "
             "down more than this much -- like a beat or miss -- tips the balance. It never outweighs them.",
    )
    sentiment_alone_up = st.number_input(
        "33. With no forward signal: profit up more than (YoY %) is Bullish",
        min_value=1.0, step=1.0, format="%.0f",
        value=float(settings.get("sentiment_profit_alone_up_pct", 25.0)), key="set_sentiment_alone_up",
        help="Applies only when no guidance change, quoted improving/cautious outlook or named-firm "
             "upgrade/downgrade was found. A steady outlook or maintained guidance counts as none.",
    )
    sentiment_alone_down = st.number_input(
        "34. With no forward signal: profit down more than (YoY %) is Bearish",
        min_value=1.0, step=1.0, format="%.0f",
        value=float(settings.get("sentiment_profit_alone_down_pct", 20.0)), key="set_sentiment_alone_down",
        help="The mirror of 33: e.g. 20 means a fall of more than 20% year on year reads Bearish.",
    )

    # Scan groups (owner, 2026-11-29; conviction.py): which of the export's scans count, and how. The names come
    # from the uploads, never from the code (this repo is public), so every group starts empty.
    st.markdown("**Scan groups** (Conviction and Sentiment)")
    st.caption("Pick which of the Stage export's scans count. **Strength / breakout** scans -- relative strength, "
               "breakouts, price-and-volume screens -- raise Conviction (3-5 of them +1, 6 or more +2); until you pick "
               "any, Conviction uses weekly RS and the 52-week high instead. **Ownership buying** (institutions or "
               "insiders buying) adds +1 to Sentiment and **Ownership selling** (insiders selling) takes 1 off, once "
               "however many of them a stock passes; these two can also take your Wrap scans and Wrap extra scans. "
               "**Growth** scans add +1 to Sentiment only when Curr Result is blank or Pending (otherwise Curr Result "
               "already rates the quarter). **Credit rating upgraded / downgraded** scans add or take 1 for the scan's 90 "
               "days, from the Wrap lists too; a downgrade in the news overrides an upgrade scan. Scans that can mean buying or selling are best left out. A scan can be in "
               "one group only. Applies at once; no refresh needed.")
    _saved_groups = normalize_scan_groups(settings.get("scan_groups"))
    _stage_stored = load_stage_analysis()
    _group_choices = scan_group_options(_stage_stored.get("tickers"), _saved_groups, wrap_scan_names(_stage_stored))
    if not any(_group_choices.values()):
        st.info("No scans in the uploaded Stage Analysis yet -- upload an export that has the Scans column first.")
    scan_group_picks = {
        _k: st.multiselect(f"35{'abcdef'[_i]}. {SCAN_GROUP_LABELS[_k]}", _group_choices[_k], default=_saved_groups[_k],
                           key=f"set_scan_group_{_k}")
        for _i, _k in enumerate(SCAN_GROUP_KEYS)}

    st.divider()
    c1, c2 = st.columns(2)
    if c1.button("Save", type="primary", width="stretch"):
        new_weekly = [int(ema_w_fast), int(ema_w_mid), int(ema_w_slow)]
        new_daily = [int(ema_d_fast), int(ema_d_mid), int(ema_d_slow)]
        _picked = [s.lower() for _names in scan_group_picks.values() for s in _names]
        _twice = sorted({s for s in _picked if _picked.count(s) > 1})
        if not (new_weekly[0] < new_weekly[1] < new_weekly[2]):
            st.error("Weekly EMA periods must be increasing: fast < medium < slow.")
        elif _twice:
            st.error("A scan can be in one group only: " + ", ".join(_twice) + ".")
        elif not (new_daily[0] < new_daily[1] < new_daily[2]):
            st.error("Daily SMA periods must be increasing: fast < medium < slow.")
        else:
            _new_settings = {
                "ema_weekly": new_weekly,
                "ema_daily": new_daily,
                "rsi_period": int(rsi_period),
                "rs_lookback_daily": int(rs_daily),
                "rs_lookback_weekly": int(rs_weekly),
                "rs_lookback_monthly": int(rs_monthly),
                "vstop_length": int(vstop_length),
                "vstop_factor": float(vstop_factor),
                "vstop_mode": vstop_mode,
                "vstop_include_incomplete_week": bool(vstop_include_incomplete),
                "trend_slope_lookback": int(trend_slope_lookback),
                "trend_near_high_low_pct": float(trend_near_pct),
                "trend_volume_ratio": float(trend_vol_ratio),
                "trend_rs_neutral": float(trend_rs_neutral),
                "trend_ma_neutral_pct": float(trend_ma_neutral_pct),
                "trend_slope_neutral_pct": float(trend_slope_neutral_pct),
                "volume_explode_ratio": float(volume_explode_ratio),
                "volume_decline_ratio": float(volume_decline_ratio),
                "tech_uptrend_min_vstop_weeks": int(tech_uptrend_min_vstop_weeks),
                "tech_uptrend_volume_ratio": float(tech_uptrend_vol_ratio),
                "ta_converge_pct": float(ta_converge_pct),
                "ta_break_pct": float(ta_break_pct),
                "ta_sr_lookback_weeks": int(ta_sr_lookback),
                "ta_sr_pivot_weeks": int(ta_sr_pivot),
                "ta_sr_reaction_pct": float(ta_sr_reaction),
                "ta_sr_reaction_weeks": int(ta_sr_reaction_weeks),
                "ta_sr_zone_pct": float(ta_sr_zone),
                "ta_sr_min_touches": int(ta_sr_touches),
                "ta_sr_recent_weeks": int(ta_sr_recent),
                "note_dropdown_options": note_dropdown_options.strip(),
                "sentiment_profit_yoy_pct": float(sentiment_profit_yoy),
                "sentiment_profit_alone_up_pct": float(sentiment_alone_up),
                "sentiment_profit_alone_down_pct": float(sentiment_alone_down),
                "scan_groups": normalize_scan_groups(scan_group_picks),
            }
            save_settings(_new_settings)
            # Queued, not drawn: st.rerun() would clear it before it could be read. Only a calculation setting needs
            # a refresh; the scan groups, note options and Sentiment thresholds apply on the next run (2026-11-29 review:
            # saving only the scan groups said "Click Refresh Data", which the caption above says is not needed).
            _queue_flash("sidebar", "success",
                         "Settings saved. Click **Refresh Data** to recompute with the new settings."
                         if calc_settings_diff(settings, {**settings, **_new_settings})
                         else "Settings saved. They apply now; no refresh needed.")
            st.rerun()
    # Resets the CALCULATION settings only -- the ones this dialog edits above.
    # It used to save dict(DEFAULT_SETTINGS), which also reset settings this
    # dialog never shows: the AI models and budgets, the news scope, the note
    # dropdown options and the fundamental-columns toggle. Two steps, because
    # one click also undoes deliberate choices here (a non-default Tech Uptrend
    # volume ratio, say): the first lists every value that would change.
    if c2.button("Reset to defaults", width="stretch"):
        st.session_state["_confirm_settings_reset"] = True
    if st.session_state.get("_confirm_settings_reset"):
        _reset_diff = calc_settings_diff(settings, DEFAULT_SETTINGS)
        if not _reset_diff:
            st.info("Every calculation setting is already at its default.")
            st.session_state.pop("_confirm_settings_reset", None)
        else:
            st.warning("Reset these calculation settings to their defaults?\n\n" + "\n".join(
                f"- `{k}`: {now} → {default}" for k, (now, default) in _reset_diff.items()))
            rc1, rc2 = st.columns(2)
            if rc1.button("Confirm reset", type="primary", width="stretch"):
                save_settings(calc_settings(DEFAULT_SETTINGS))
                st.session_state.pop("_confirm_settings_reset", None)
                _queue_flash("sidebar", "success", "Reset to defaults. Click **Refresh Data** to recompute with default settings.")
                st.rerun()
            if rc2.button("Cancel", width="stretch", key="cancel_settings_reset"):
                st.session_state.pop("_confirm_settings_reset", None)
                st.rerun(scope="fragment")    # re-draw the dialog, don't close it

    st.divider()
    st.markdown("**Login (optional)**")
    cloud_secret_active = False
    try:
        cloud_secret_active = "AUTH_USERNAME" in st.secrets and "AUTH_PASSWORD" in st.secrets
    except Exception:
        pass

    if cloud_secret_active:
        st.caption(
            "A login is already configured via Streamlit secrets (AUTH_USERNAME/AUTH_PASSWORD) — "
            "that takes priority over anything set here. To change it, edit the secret in your "
            "Streamlit Cloud app's Settings → Secrets."
        )
    else:
        current_user, _ = get_auth_credentials()
        if current_user:
            st.caption(f"Login is currently required. Signed-in username: **{current_user}**.")
        else:
            st.caption(
                "No login is required yet — anyone with the app URL can use it. Set a username "
                "and password below to require sign-in."
            )
        l1, l2 = st.columns(2)
        new_username = l1.text_input("Username", value=current_user or "", key="set_auth_username")
        new_password = l2.text_input("Password", type="password", key="set_auth_password")

        lc1, lc2 = st.columns(2)
        if lc1.button("Save login", width="stretch"):
            if not new_username.strip() or not new_password:
                st.error("Enter both a username and a password.")
            else:
                save_auth_credentials_local(new_username.strip(), new_password)
                st.success("Login saved. It applies on your next visit (local file, not committed to git).")
        if current_user and lc2.button("Disable login", width="stretch"):
            clear_auth_credentials_local()
            st.session_state.authenticated = False
            st.success("Login disabled — app is open again.")
            st.rerun()

        st.caption(
            "This saves to a local `auth_config.json` file (gitignored). For an app deployed on "
            "Streamlit Community Cloud, prefer setting AUTH_USERNAME/AUTH_PASSWORD as Streamlit "
            "secrets instead — local file changes there don't survive a redeploy."
        )


def _apply_watchlist_tickers(market, market_label, existing_tickers, candidate_tickers, interested):
    from stock_data import save_interested
    """Validates `candidate_tickers` against Yahoo Finance (skipping
    tickers already known-valid in `existing_tickers`), saves the
    watchlist + Interested flags, pushes to GitHub if configured, and
    reruns. Shared by the manual per-row editor's Save button and the
    bulk-upload handler so both go through the exact same validate/save/
    push sequence instead of duplicating it."""
    with st.spinner("Validating new tickers..."):
        valid_tickers = []
        for t in candidate_tickers:
            if t in existing_tickers:  # Already known to be valid
                valid_tickers.append(t)
                continue
            ok = validate_ticker(t)
            if ok:
                valid_tickers.append(t)
            elif ok is None:
                # Yahoo answered nothing at all, not even for a control symbol
                # (throttling), so this says nothing about the ticker. Keep it;
                # a real typo shows up as an empty row after the next refresh.
                valid_tickers.append(t)
                _queue_flash(market, "warning", f"Couldn't check '{t}' — Yahoo Finance isn't responding right now. "
                             "Added anyway; if it shows no prices after the next refresh, it's a typo.")
            else:
                _queue_flash(market, "error", f"'{t}' doesn't return any price data from Yahoo Finance — dropping it.")
                interested.discard(t)

    save_watchlist(market, valid_tickers)
    save_interested(interested)

    # Saving a watchlist is an allowed refresh trigger, but only the tickers
    # that have no snapshot row actually need one. This used to call
    # fetch_all_markets(None) -- the None loads EVERY watchlist, so editing one
    # market refetched all ~118 tickers, and since it ran unconditionally, even
    # deleting a ticker or saving an unchanged list paid the full price. At
    # roughly 5 Yahoo requests per ticker plus a deliberate 0.5s pause between
    # them (see fetch_snapshot), that is minutes of blocked UI for a one-ticker
    # edit.
    #
    # Reusing a row fetched under a DIFFERENT watchlist is safe: rows are
    # per-ticker, not per-market. fetch_all_markets groups by each ticker's
    # permanent ticker_index.json assignment "independent of which watchlist(s)
    # it's filed under" (see its docstring), so the same ticker yields the same
    # row whichever list it sits in.
    from stock_data import load_settings as _load_settings_now
    _curr_settings = _load_settings_now()

    # The rows reused below come from the LOCAL snapshot, which is up to a pull
    # interval behind the data repo, and the result is pushed with a fresh
    # generated_at -- so it would win over a newer workflow commit. Pull first;
    # a newer local copy is kept (pull_generated_files never goes backwards).
    _sync_token, _sync_repo, _sync_branch = get_data_repo_config(st.secrets)
    if _sync_token and _sync_repo and not os.environ.get("SKIP_GITHUB_PULL"):
        refresh_snapshot_from_repo(_sync_token, _sync_repo, _sync_branch)

    _snapshot = load_data_snapshot() or {}
    _as_of_box = [_snapshot.get("as_of")]
    _short_history = {}

    def _fetch_new(tickers_needed):
        with st.spinner(f"Fetching {len(tickers_needed)} new ticker(s) from Yahoo Finance..."):
            # Pass the real market key so the benchmark fallback is right for any
            # ticker backfill_ticker_indices could not classify.
            _c, _fetched_as_of, _fetched = fetch_all_markets({market: tickers_needed}, settings=_curr_settings,
                                                             short_history=_short_history)
        _as_of_box[0] = _fetched_as_of
        return _fetched.get(market, [])

    _merged, _to_fetch = rebuild_snapshot_for_market(
        _snapshot.get("per_market") or {}, market, valid_tickers, _fetch_new
    )
    _as_of = _as_of_box[0] or datetime.now().strftime("%Y-%m-%d %H:%M")

    # Every reused row carries the flags/notes/AI fields of the snapshot it came
    # from, and this result is written to disk AND pushed. The dashboard hides
    # that (it re-enriches on every render) but refresh_expert_views.py reads the
    # pushed rows' `flag` and `note` straight into its prompt. Same call the
    # judging jobs make after their own substitutions -- stock_data.enrich_rows.
    enrich_rows([r for _rows in _merged.values() for r in _rows], _curr_settings)

    # Rows reused from the snapshot keep the stamps they were computed under.
    # Stamping current settings/code over them flipped snapshot_is_usable from
    # False to True, so a save right after a settings change (or a calc-code
    # deploy) hid the "out of date" warning while showing -- and pushing to
    # GitHub -- indicators computed the old way. Only the newly fetched rows are
    # current, so when the base snapshot wasn't, the result isn't either.
    _provenance = None
    if (_snapshot.get("per_market") and not snapshot_calc_matches(_snapshot, _curr_settings)):
        _provenance = {"settings": _snapshot.get("settings") or {},
                       "code_version": _snapshot.get("code_version")}
    _persist_and_serve(_merged, _as_of, _curr_settings, short_history=_short_history,
                       provenance=_provenance)
    _bump_refresh()
    _reused = len(valid_tickers) - len(_to_fetch)
    # Every message below is queued for the tab, shown after the rerun this
    # function ends with (see _queue_flash).
    if _to_fetch:
        _queue_flash(market, "success",
            f"Saved {market_label} with {len(valid_tickers)} tickers — "
            f"fetched {len(_to_fetch)} new, reused {_reused} from the last snapshot."
        )
    else:
        _queue_flash(market, "success",
            f"Saved {market_label} with {len(valid_tickers)} tickers — "
            "no Yahoo fetch needed, every ticker was already in the snapshot."
        )

    # validate_ticker accepts any ticker Yahoo has a bar for, but a row needs
    # MIN_DAILY_BARS of history -- say so now rather than letting a new listing
    # simply never appear in the table.
    if _short_history:
        _queue_flash(market, "warning",
            "Saved, but not enough price history to show yet: "
            + ", ".join(f"{t} ({v['bars']} trading day{'s' if v['bars'] != 1 else ''})"
                        for t, v in sorted(_short_history.items()))
            + f". Tickers appear in the table once they have {MIN_DAILY_BARS} trading days."
        )

    gh_token, gh_repo, gh_branch = get_data_repo_config(st.secrets)
    if gh_token and gh_repo:
        with st.spinner("Pushing watchlist to GitHub..."):
            ok, msg = push_all_config(gh_token, gh_repo, gh_branch, filenames=["watchlist.json", "interested.json", "data_snapshot.json", "ticker_index.json"], message=f"Update {market_label}")
            if ok:
                _queue_flash(market, "success", "Successfully pushed to GitHub!")
            else:
                _queue_flash(market, "error", f"Failed to push to GitHub: {msg}")

    st.rerun()


def render_watchlist_editor(market, watchlists):
    from stock_data import load_interested, load_markets_registry
    import pandas as pd

    market_label = load_markets_registry().get(market, {}).get("label", market)
    tickers = watchlists.get(market, [])
    st.caption(f"{len(tickers)} tickers")

    interested = load_interested()

    with st.expander("⬆️ Bulk add tickers (.csv or .txt)", expanded=False):
        st.caption(
            "One ticker per line, or comma-separated. For a CSV, put tickers in a column named "
            "'Ticker' (or the first column if there's no header). New tickers are added to the "
            "existing watchlist -- nothing gets removed."
        )
        uploaded = st.file_uploader(
            "Upload file", type=["csv", "txt"], key=f"bulk_upload_{market}", label_visibility="collapsed",
        )
        if uploaded is not None:
            raw_tickers = []
            try:
                if uploaded.name.lower().endswith(".csv"):
                    up_df = pd.read_csv(uploaded)
                    col = next((c for c in up_df.columns if str(c).strip().lower() == "ticker"), None)
                    if col is not None:
                        raw_tickers = up_df[col].astype(str).tolist()
                    else:
                        # No column literally named "Ticker" -- pandas always
                        # treats row 1 as a header, so for a bare headerless
                        # list (just tickers, one per line) the very first
                        # ticker would otherwise be silently swallowed as the
                        # column name instead of a value. Recover it by
                        # treating the header text as a candidate ticker too;
                        # if it turns out to be a genuine unrecognized header
                        # (e.g. "Symbol"), that's a harmless extra entry --
                        # validate_ticker() rejects it later same as any typo,
                        # which is a much safer failure mode than silently
                        # losing real data.
                        first_col = up_df.columns[0]
                        raw_tickers = [str(first_col)] + up_df[first_col].astype(str).tolist()
                else:
                    text = uploaded.read().decode("utf-8", errors="ignore")
                    raw_tickers = [line for line in text.replace(",", "\n").splitlines() if line.strip()]
            except Exception as e:
                st.error(f"Couldn't read the uploaded file: {e}")

            cleaned = []
            for t in raw_tickers:
                t = watchlist_moves.clean_ticker(t)
                if t and t != "NAN" and t not in cleaned:
                    cleaned.append(t)

            new_from_upload = [t for t in cleaned if t not in tickers]
            already_present = len(cleaned) - len(new_from_upload)

            if not cleaned:
                st.warning("No tickers found in the uploaded file.")
            else:
                st.write(
                    f"Found {len(cleaned)} ticker(s) in the file: {len(new_from_upload)} new, "
                    f"{already_present} already in the watchlist."
                )
                if st.button(
                    f"Add {len(new_from_upload)} new ticker(s)",
                    key=f"bulk_add_confirm_{market}",
                    disabled=not new_from_upload,
                    type="primary",
                ):
                    merged = tickers + new_from_upload
                    _apply_watchlist_tickers(market, market_label, tickers, merged, interested)

    data = []
    for t in tickers:
        data.append({
            "Ticker": t,
            "Interested": t in interested,
        })

    df = pd.DataFrame(data, columns=["Ticker", "Interested"])
    if df.empty:
        df = pd.DataFrame(columns=["Ticker", "Interested"])

    df = df.astype({"Ticker": "string", "Interested": "boolean"})
    
    st.caption("💡 **Tip:** To remove a ticker, click the row's leftmost edge to select the entire row, then press Delete or click the trash icon.")
        
    edited_df = st.data_editor(
        df,
        num_rows="dynamic",
        width="stretch",
        key=f"watchlist_editor_{market}",
        hide_index=True,
        column_config={
            "Ticker": st.column_config.TextColumn(
                "Ticker" if market == "us_invested" else ("Ticker (needs .NS/.BO)" if market == "india_invested" else "Ticker (as recognized by Yahoo Finance)"),
                required=True
            ),
            "Interested": st.column_config.CheckboxColumn(
                "Interested", help="Tick the tickers you're interested in. Shows as the Interested column in the table."
            ),
        }
    )
    
    if st.button(f"Save {market_label}", type="primary", key=f"save_watchlist_{market}"):
        new_tickers = []
        for idx, row in edited_df.iterrows():
            # clean_ticker, not strip(): a pasted cell kept a line break INSIDE the ticker (2026-12-18).
            t = watchlist_moves.clean_ticker(row["Ticker"])
            if not t or t == "NAN": continue
            if t not in new_tickers:
                new_tickers.append(t)

            # A never-touched checkbox in a newly added row comes back as pd.NA,
            # and bool(pd.NA) RAISES rather than returning False -- so guard on
            # pd.notna first. Can't use `is True` either: iterrows() hands back
            # numpy bools, which fail an identity test against the builtin.
            flag = row["Interested"]
            if pd.notna(flag) and bool(flag):
                interested.add(t)
            else:
                interested.discard(t)

        _apply_watchlist_tickers(market, market_label, tickers, new_tickers, interested)


# ---------- Move stocks between watchlists (owner, 2026-11-20) ----------
#
# One grid: a row per stock (India first, then US), a tick box per registered watchlist -- the combined tabs are
# views, not lists, so they are never a column. The plan (what a tick means, what is removed, the order inside
# a list) is watchlist_moves.plan_changes; this is only the screen and the save.
#
# It is a st.dialog, i.e. a FRAGMENT: a tick reruns the dialog alone, not the eleven tabs behind it, and
# NOTHING is written until "Save all changes" (the edits live in session_state under mv_*). Every tick of the
# editor is copied into mv_ticks at the end of each fragment run, and the editor's key carries a version and the
# filter text, so adding a stock or changing the filter rebuilds the grid from mv_ticks instead of losing ticks.

MOVE_STATE_KEYS = ("mv_ticks", "mv_added", "mv_confirm", "mv_ver", "mv_names", "mv_msg", "mv_search")


def reset_move_state():
    """Forgets a previous visit to the grid: it opens from the saved lists every time. The widgets' own keys
    (the editor, the add box) carry the grid's version, which starts from a number no earlier visit used
    (mv_open_n), so a new visit never inherits an old visit's ticks or typing."""
    for k in MOVE_STATE_KEYS:
        st.session_state.pop(k, None)
    st.session_state["mv_open_n"] = st.session_state.get("mv_open_n", 0) + 1


def _apply_membership_changes(plan, labels):
    """Writes the lists the grid planned, gives every changed watchlist its snapshot rows (fetching only a stock
    no list had), and pushes -- the same sequence as _apply_watchlist_tickers, for several lists at once.
    Returns (ok, message)."""
    from stock_data import load_settings as _load_settings_now

    save_watchlists(plan["lists"])
    settings_now = _load_settings_now()
    sync_token, sync_repo, sync_branch = get_data_repo_config(st.secrets)
    if sync_token and sync_repo and not os.environ.get("SKIP_GITHUB_PULL"):
        refresh_snapshot_from_repo(sync_token, sync_repo, sync_branch)

    snapshot = load_data_snapshot() or {}
    per_market = {m: list(rows) for m, rows in (snapshot.get("per_market") or {}).items()}
    # Rows are looked up in `pool`, which keeps every row the snapshot had (and every row fetched on the way),
    # while `per_market` takes each changed list's rebuilt block. Rebuilding in place would lose a stock moved
    # out of the first changed list before the second one asked for its row -- and fetch it again from Yahoo.
    pool = {m: list(rows) for m, rows in per_market.items()}
    as_of_box = [snapshot.get("as_of")]
    short_history = {}
    fetched = []
    for market in plan["changed"]:
        def _fetch_new(needed, _market=market):
            with st.spinner(f"Fetching {len(needed)} new ticker(s) from Yahoo Finance..."):
                _c, fetched_as_of, fresh = fetch_all_markets({_market: needed}, settings=settings_now,
                                                             short_history=short_history)
            as_of_box[0] = fetched_as_of
            fetched.extend(needed)
            return fresh.get(_market, [])

        rebuilt, _ = rebuild_snapshot_for_market(pool, market, plan["lists"].get(market, []), _fetch_new)
        per_market[market] = rebuilt[market]
        known = {r.get("ticker") for rows in pool.values() for r in rows}
        pool["_fetched"] = pool.get("_fetched", []) + [r for r in rebuilt[market] if r.get("ticker") not in known]
    as_of = as_of_box[0] or datetime.now().strftime("%Y-%m-%d %H:%M")
    enrich_rows([r for rows in per_market.values() for r in rows], settings_now)
    provenance = None
    if snapshot.get("per_market") and not snapshot_calc_matches(snapshot, settings_now):
        provenance = {"settings": snapshot.get("settings") or {}, "code_version": snapshot.get("code_version")}
    _persist_and_serve(per_market, as_of, settings_now, short_history=short_history, provenance=provenance)
    _bump_refresh()

    text = (f"Saved: {len(plan['moves'])} stock(s) moved across {len(plan['changed'])} watchlist(s)"
            + (f", {len(plan['added'])} new" if plan["added"] else "")
            + (f", {len(plan['orphans'])} removed from the app" if plan["orphans"] else "") + ".")
    if short_history:
        text += (" Not enough price history to show yet: "
                 + ", ".join(sorted(short_history)) + f" (needs {MIN_DAILY_BARS} trading days).")
    gh_token, gh_repo, gh_branch = get_data_repo_config(st.secrets)
    if gh_token and gh_repo:
        ok, msg = push_all_config(gh_token, gh_repo, gh_branch,
                                  filenames=["watchlist.json", "interested.json", "data_snapshot.json",
                                             "ticker_index.json"],
                                  message="Move stocks between watchlists")
        if not ok:
            return False, f"{text} But the push to GitHub failed: {msg}"
    return True, text


@st.dialog("Move stocks between watchlists", width="large")
def move_stocks_dialog():
    import pandas as pd

    wm = watchlist_moves
    registry = load_markets_registry()
    watchlists = load_watchlists()
    markets = [m for m in registry if m in watchlists]
    labels = {m: (registry[m] or {}).get("label", m) for m in markets}
    by_label = {labels[m]: m for m in markets}
    ss = st.session_state

    if "mv_ticks" not in ss:
        ss["mv_ticks"] = {t: set(ms) for t, ms in wm.current_ticks(watchlists, markets).items()}
        ss["mv_added"], ss["mv_confirm"], ss["mv_msg"] = [], False, []
        ss["mv_ver"] = ss.get("mv_open_n", 0) * 1000
        snap = load_data_snapshot() or {}
        ss["mv_names"] = {r.get("ticker"): r.get("company_name") or ""
                          for rows in (snap.get("per_market") or {}).values() for r in rows}
    ticks, added, names, ver = ss["mv_ticks"], ss["mv_added"], ss["mv_names"], ss["mv_ver"]

    st.caption("Tick a box to put a stock in that watchlist, untick to take it out. Nothing is saved until you "
               "press **Save all changes**.")
    for kind, text in ss["mv_msg"]:
        (st.error if kind == "error" else st.warning if kind == "warning" else st.success)(text)
    add_box = st.container()
    search = st.text_input("Filter the list", key="mv_search", placeholder="Ticker or company name").strip().upper()

    shown = [t for t in wm.row_order(list(ticks), added)
             if not search or search in t or search in (names.get(t) or "").upper()]
    if shown:
        cols = ["Ticker", "Company"] + [labels[m] for m in markets]
        df = pd.DataFrame([{"Ticker": t, "Company": ("🆕 " if t in added else "") + (names.get(t) or ""),
                            **{labels[m]: m in ticks[t] for m in markets}} for t in shown], columns=cols)
        edited = st.data_editor(
            df, hide_index=True, width="stretch", height=min(440, 40 + 35 * len(df)),
            disabled=["Ticker", "Company"], key=f"mv_editor_{ver}_{search}",
            # Pixel widths so the eight watchlists fit the dialog without a sideways scroll; a long label is
            # cut in the header and shown in full on hover (help).
            column_config={"Ticker": st.column_config.TextColumn("Ticker", pinned=True, width=125),
                           "Company": st.column_config.TextColumn("Company", width=190),
                           **{labels[m]: st.column_config.CheckboxColumn(labels[m], help=labels[m], width=104)
                              for m in markets}},
        )
        for _, row in edited.iterrows():
            ticks[row["Ticker"]] = {by_label[lab] for lab in by_label
                                    if pd.notna(row[lab]) and bool(row[lab])}
    else:
        st.info("No stock matches the filter.")

    # The add box is drawn above the grid but runs after it, so the ticks just made are already in mv_ticks.
    with add_box:
        c1, c2 = st.columns([5, 1], vertical_alignment="bottom")
        typed = c1.text_input("Add stocks (ticker, comma separated; Indian stocks need .NS or .BO)",
                              key=f"mv_add_text_{ver}")
        if c2.button("Add", key=f"mv_add_btn_{ver}", width="stretch"):
            msgs = []
            wanted = wm.parse_tickers(typed)
            for t in wanted:
                if t in ticks:
                    msgs.append(("warning", f"{t} is already in the list."))
                    continue
                with st.spinner(f"Checking {t}..."):
                    ok = validate_ticker(t)
                if ok is False:
                    msgs.append(("error", f"'{t}' doesn't return any price data from Yahoo Finance — not added."))
                    continue
                if ok is None:
                    msgs.append(("warning", f"Couldn't check '{t}' (Yahoo Finance isn't responding). Added anyway; "
                                            "if it shows no prices after the next refresh, it's a typo."))
                ticks[t] = set()
                added.append(t)
            if added and any(t in added for t in wanted):
                msgs.append(("success", "Added at the top of the grid: tick the watchlists they belong in. "
                                        "A new stock ticked nowhere is not added."))
            ss["mv_msg"], ss["mv_ver"] = msgs, ver + 1
            st.rerun(scope="fragment")

    plan = wm.plan_changes(watchlists, markets, ticks, added)
    order = wm.row_order(list(plan["moves"]), added)
    if plan["skipped_new"]:
        st.info("Not ticked anywhere, so not added: " + ", ".join(plan["skipped_new"]))
    with st.expander(f"Review the changes ({len(order)})", expanded=False):
        if not order:
            st.caption("Nothing changed yet.")
        for t in order:
            st.markdown(f"**{t}** {names.get(t) or ''} — {wm.describe_move(plan['moves'][t], labels)}")

    def _save():
        with st.spinner("Saving..."):
            ok, text = _apply_membership_changes(plan, labels)
        ss_flash = ("ok" if ok else "error", text)
        reset_move_state()
        st.session_state["_mv_flash"] = ss_flash
        st.rerun()

    if plan["orphans"] and ss["mv_confirm"]:
        st.warning(
            f"{len(plan['orphans'])} stock(s) are ticked in no watchlist, so they will be REMOVED from the app: "
            + ", ".join(plan["orphans"]) + ". Their notes and flags stay, but the stock disappears from every tab.")
        b1, b2 = st.columns(2)
        if b1.button("Remove them and save all", type="primary", key="mv_confirm_go", width="stretch"):
            _save()
        if b2.button("Go back", key="mv_confirm_back", width="stretch"):
            ss["mv_confirm"] = False
            st.rerun(scope="fragment")
    else:
        ss["mv_confirm"] = False
        if st.button(f"Save all changes ({len(order)})", type="primary", key="mv_save", width="stretch",
                     disabled=not order):
            if plan["orphans"]:
                ss["mv_confirm"] = True
                st.rerun(scope="fragment")
            else:
                _save()



# ---------- Edit theses (owner, 2026-12-20) ----------
#
# A grid for writing many theses at once: a row per stock of the watchlist picked at the top, the Thesis column
# editable. Like the Move stocks grid it is a st.dialog (a FRAGMENT: typing reruns the dialog alone) and nothing is
# written until "Save theses". Every cell typed is copied into th_edits at the end of each fragment run, so picking
# another watchlist or filtering keeps what was typed; the editor's key carries a per-visit number, the watchlist
# and the filter, so a new visit never inherits an old one's cells. What is saved is
# ticker_notes.thesis_changes(notes, th_edits), worked out again on the file as it is at the click, so a cell left
# as it was never rewrites an entry. The note and the flag are kept (apply_theses). A cell is one line: a long
# thesis is easier in the sidebar's Ticker Notes box.

THESIS_STATE_KEYS = ("th_edits", "th_ver", "th_names", "th_search")


def reset_thesis_state():
    """Forgets a previous visit to the grid: it opens from the saved theses every time."""
    for k in THESIS_STATE_KEYS:
        st.session_state.pop(k, None)
    st.session_state["th_open_n"] = st.session_state.get("th_open_n", 0) + 1


@st.dialog("Edit theses", width="large")
def edit_theses_dialog():
    import pandas as pd

    registry = load_markets_registry()
    watchlists = load_watchlists()
    markets = [m for m in registry if m in watchlists]
    if not markets:
        st.info("No watchlists yet.")
        return
    labels = {m: (registry[m] or {}).get("label", m) for m in markets}
    ss = st.session_state
    notes = load_ticker_notes()
    if "th_edits" not in ss:
        ss["th_edits"] = {}
        ss["th_ver"] = ss.get("th_open_n", 0) * 1000
        snap = load_data_snapshot() or {}
        ss["th_names"] = {r.get("ticker"): r.get("company_name") or ""
                          for rows in (snap.get("per_market") or {}).values() for r in rows}
    edits, names, ver = ss["th_edits"], ss["th_names"], ss["th_ver"]

    st.caption("Type each stock's thesis in the Thesis column. Nothing is saved until you press **Save theses**. "
               "A thesis is shown in the Thesis column and shared with Claude chat (notes and flags are not). "
               "For a long thesis, the sidebar's Ticker Notes box is easier.")
    c1, c2 = st.columns([2, 3], vertical_alignment="bottom")
    if ss.get("th_market") not in markets:
        ss.pop("th_market", None)
    market = c1.selectbox("Watchlist", markets, format_func=lambda m: labels[m], key="th_market")
    search = c2.text_input("Filter the list", key="th_search", placeholder="Ticker or company name").strip().upper()

    shown = [t for t in dict.fromkeys(watchlists.get(market) or [])
             if not search or search in t.upper() or search in (names.get(t) or "").upper()]
    if shown:
        df = pd.DataFrame([{"Ticker": t, "Company": names.get(t) or "",
                            "Thesis": edits.get(t, get_ticker_thesis(notes, t))} for t in shown],
                          columns=["Ticker", "Company", "Thesis"])
        edited = st.data_editor(
            df, hide_index=True, width="stretch", height=min(440, 40 + 35 * len(df)),
            disabled=["Ticker", "Company"], key=f"th_editor_{ver}_{market}_{search}",
            column_config={"Ticker": st.column_config.TextColumn("Ticker", pinned=True, width=125),
                           "Company": st.column_config.TextColumn("Company", width=190),
                           "Thesis": st.column_config.TextColumn("Thesis", width="large", max_chars=2000)},
        )
        for _, row in edited.iterrows():
            edits[row["Ticker"]] = row["Thesis"] if isinstance(row["Thesis"], str) else ""
    else:
        st.info("No stock matches the filter." if search else "This watchlist has no stocks.")

    changes = thesis_changes(notes, edits)
    with st.expander(f"Review the changes ({len(changes)})", expanded=False):
        if not changes:
            st.caption("Nothing changed yet.")
        for t, text in sorted(changes.items()):
            st.markdown(f"**{t}** — " + (md_escape_preview(text) if text else "*(thesis cleared)*"))

    if st.button(f"Save theses ({len(changes)})", type="primary", key="th_save", width="stretch",
                 disabled=not changes):
        fresh = load_ticker_notes()
        saved = thesis_changes(fresh, edits)
        apply_theses(fresh, saved)
        save_ticker_notes(fresh)
        reset_thesis_state()
        st.session_state["_th_flash"] = ("ok", f"Saved {len(saved)} thesis change(s). They are pushed to the data "
                                               "repo automatically and reach Claude chat with the next data refresh.")
        st.rerun()


def md_escape_preview(text, limit=80):
    """A thesis as one escaped Markdown line for the review list: cut at `limit` characters, Markdown and `$`
    (Streamlit's LaTeX) escaped so the text shows as typed."""
    one = " ".join(str(text).split())
    one = (one[:limit] + "…") if len(one) > limit else one
    return re.sub(r"([\\`*_{}\[\]()#+\-.!|$<>~])", r"\\\1", one)


OPERATOR_CHOICES = [">", "<", ">=", "<=", "=="]


def reset_builder_keys(key_prefix):
    """Drops every st.session_state entry belonging to one condition
    builder.

    Needed because Streamlit applies a widget's index=/value=/default= only
    the FIRST time it sees that widget's key -- after that, whatever is in
    session_state wins. So opening the edit form on a condition would show
    leftovers from the last time that same key rendered (the previous
    condition edited in that slot, or a half-typed value someone cancelled
    out of) instead of the condition actually being edited. Clearing the
    keys first makes the next render a genuine first render, so the
    initial= defaults land.

    Call on ENTERING and on LEAVING edit mode: leaving matters too, or the
    edit form's values would leak into the plain "add a condition" builder,
    which shares the widget-key namespace by design."""
    for k in [k for k in st.session_state if k.startswith(f"{key_prefix}_")]:
        del st.session_state[k]


def _initial_index(options, value, default=0):
    """index= for a selectbox/radio, tolerating a value that isn't in the
    list (a metric hidden by a settings toggle, a referenced alert since
    deleted). Falls back rather than raising, so a stale condition stays
    editable instead of breaking the whole tab."""
    try:
        return options.index(value)
    except (ValueError, AttributeError):
        return default


def render_condition_builder(key_prefix, metric_names, filterable_metrics, logic_choice, available_rules=None, exclude_rule_id=None, definitions=None, initial=None, submit_label="＋ Add condition"):
    """Renders one full condition-builder row (Metric A / Operator / Compare
    to / Value / Add button) shared by the watchlist custom-filter builder,
    the new-rule builder, and each existing rule's inline condition editor
    -- one implementation instead of three near-duplicates.

    When Metric A is a categorical field (Trend, Vol Trend, VStop Dir, Tech
    Uptrend -- see filters.CATEGORICAL_METRICS), the Operator/Compare-to/
    Value widgets are replaced with a multiselect of that metric's real
    values and the operator is fixed to "in" -- so instead of typing
    "Downtrend" and hoping it's spelled/capitalized exactly right, you pick
    from the real list, and can match several at once (e.g. Trend in
    [Downtrend, Strong Downtrend]).

    A condition can alternatively reference another saved alert
    ({"type": "rule", "rule_id": ...}) -- true iff that alert is currently
    matching this ticker. `available_rules` supplies the pickable alerts;
    `exclude_rule_id` hides the rule being edited so it can't reference
    itself.

    `definitions` (metric key -> text, from metric_definitions()) drives a
    caption under each metric picker explaining the currently-selected
    metric. Optional and sparse by design: metrics without an entry just get
    no caption, so a metric that has never been documented is still usable.

    `initial` pre-fills every widget from an existing condition, turning the
    builder into an edit form (pair it with submit_label="💾 Save changes").
    The caller must call reset_builder_keys(key_prefix) when entering edit
    mode -- see that function for why the defaults alone aren't enough.

    Returns a finished condition dict (with "logic" set to `logic_choice`,
    ready to append to a conditions list) the moment the submit button is
    clicked with valid inputs, else None."""
    definitions = definitions or {}
    initial = initial or {}
    label_by_metric = {v: k for k, v in filterable_metrics.items()}

    def _explain(metric_key, container=st):
        text = definitions.get(metric_key)
        if text:
            container.caption(f"ℹ️ {text}")
    condtype_options = ["Metric comparison", "Reference another alert"]
    condition_type = st.radio(
        "Condition type",
        condtype_options,
        index=1 if initial.get("type") == "rule" else 0,
        key=f"{key_prefix}_condtype",
        horizontal=True,
        help="A metric comparison tests a metric value; 'Reference another alert' is true "
             "whenever that saved alert is currently matching this ticker.",
    )
    if condition_type == "Reference another alert":
        options = [
            r for r in (available_rules or [])
            if r.get("enabled", True) and r.get("conditions") and r.get("id") != exclude_rule_id
        ]
        if not options:
            st.caption("No other saved alerts to reference yet — create one in the Alert Rules tab first.")
            return None
        rule_labels = [f"{r.get('name') or '(unnamed)'} [{r['id']}]" for r in options]
        rule_by_label = dict(zip(rule_labels, options))
        # The referenced alert may since have been disabled, emptied or
        # deleted, which drops it out of `options` -- fall back to the first
        # rather than raising, so the condition stays editable.
        init_ref = next((lbl for lbl, r in rule_by_label.items()
                         if r["id"] == initial.get("rule_id")), None)
        rc1, rc2 = st.columns([4, 1])
        sel_label = rc1.selectbox("Alert to reference", rule_labels,
                                  index=_initial_index(rule_labels, init_ref),
                                  key=f"{key_prefix}_refrule")
        if rc2.button(submit_label, key=f"{key_prefix}_addbtn"):
            return {"type": "rule", "rule_id": rule_by_label[sel_label]["id"], "logic": logic_choice}
        return None

    init_a_label = label_by_metric.get(initial.get("metric_a"))
    metric_a_label = st.selectbox("Metric A", metric_names,
                                  index=_initial_index(metric_names, init_a_label),
                                  key=f"{key_prefix}_a")
    metric_a_key = filterable_metrics[metric_a_label]
    _explain(metric_a_key)
    categorical_options = CATEGORICAL_METRICS.get(metric_a_key)

    if categorical_options:
        # Only reuse the stored value as the default when it belongs to THIS
        # metric's option list -- switching Metric A mid-edit (Trend ->
        # Vol Trend) must not carry "Strong Uptrend" into a list that has no
        # such option, which Streamlit would reject.
        init_cat = [v for v in (initial.get("value") or []) if v in categorical_options] \
            if isinstance(initial.get("value"), list) else []
        c1, c2 = st.columns([4, 1])
        selected = c1.multiselect(
            "Value(s) — matches if Trend/Vol Trend/etc. is ANY of these",
            options=categorical_options, default=init_cat, key=f"{key_prefix}_catval",
        )
        if c2.button(submit_label, key=f"{key_prefix}_addbtn"):
            if not selected:
                st.warning("Select at least one value.")
                return None
            return {
                "metric_a": metric_a_key, "operator": "in", "compare_type": "value",
                "value": selected, "logic": logic_choice,
            }
        return None

    c1, c2, c3 = st.columns([1, 1.5, 2])
    operator_choice = c1.selectbox("Op", OPERATOR_CHOICES,
                                   index=_initial_index(OPERATOR_CHOICES, initial.get("operator")),
                                   key=f"{key_prefix}_op")
    ctype_options = ["Metric", "Fixed value"]
    # Defaults to "Metric" for a fresh add, matching the pre-edit-mode
    # behaviour where this radio simply took its first option.
    ctype_index = 1 if initial.get("compare_type") == "value" else 0
    compare_type = c2.radio("Compare to", ctype_options, index=ctype_index,
                            key=f"{key_prefix}_ctype", horizontal=True)
    if compare_type == "Metric":
        init_b_label = label_by_metric.get(initial.get("metric_b"))
        # Numeric metrics only: a text Metric B (Trend, Flag, Company Name...)
        # can't be scaled by the multiplier/offset below, and used to crash the
        # whole app when evaluated -- see filters.TEXT_METRICS.
        metric_b_names = [n for n in metric_names if filterable_metrics[n] not in TEXT_METRICS]
        metric_b_label = c3.selectbox("Metric B", metric_b_names,
                                      index=_initial_index(metric_b_names, init_b_label),
                                      key=f"{key_prefix}_b")
        _explain(filterable_metrics[metric_b_label], container=c3)
        mc1, mc2, mc3 = st.columns([1, 1, 1])
        multiplier = mc1.number_input(
            "× Multiplier (optional)",
            # `is None`, not `or`: editing a saved 0 multiplier must show 0, not 1.
            value=1.0 if initial.get("multiplier") is None else float(initial["multiplier"]),
            step=0.1, format="%.2f", key=f"{key_prefix}_mult",
            help="e.g. set to 1.4 for 'Vol 10D Avg >= 1.4 × Vol 100D Avg'.",
        )
        offset = mc2.number_input("+ Offset (optional)", value=float(initial.get("offset") or 0.0),
                                  step=0.1, format="%.2f", key=f"{key_prefix}_off")
        if mc3.button(submit_label, key=f"{key_prefix}_addbtn"):
            cond = {
                "metric_a": metric_a_key, "operator": operator_choice, "compare_type": "metric",
                "metric_b": filterable_metrics[metric_b_label], "logic": logic_choice,
            }
            if multiplier != 1.0:
                cond["multiplier"] = multiplier
            if offset != 0.0:
                cond["offset"] = offset
            return cond
        return None
    else:
        vc1, vc2 = st.columns([2, 1])
        # A stored 45.0 must come back as "45", not "45.0" -- round-tripping
        # through parse_filter_value_text would otherwise rewrite every
        # untouched integer threshold the first time a condition is edited.
        init_val = initial.get("value") if initial.get("compare_type") == "value" else None
        if isinstance(init_val, float) and init_val.is_integer():
            init_val_text = str(int(init_val))
        elif init_val is None or isinstance(init_val, list):
            init_val_text = "0"
        else:
            init_val_text = str(init_val)
        value_text = vc1.text_input(
            "Value", value=init_val_text, key=f"{key_prefix}_val",
            help="A number (e.g. 45, 1,000,000, 5%, 10L, 2Cr, 3M) or a word for boolean-like metrics, "
                 "e.g. Yes / No for Tech Uptrend.",
        )
        if vc2.button(submit_label, key=f"{key_prefix}_addbtn"):
            parsed = parse_filter_value_text(value_text)
            # A numeric metric against text that is not a number never matches
            # (filters.passes_filter fails it closed), so say so instead of
            # saving a condition that silently matches nothing.
            if (isinstance(parsed, str) and metric_a_key not in TEXT_METRICS
                    and parsed.lower() not in ("yes", "no", "true", "false")):
                st.error(f"\"{parsed}\" is not a number. Type e.g. 45, 1,000,000, 5%, 10L or 2Cr.")
                return None
            return {
                "metric_a": metric_a_key, "operator": operator_choice, "compare_type": "value",
                "value": parsed, "logic": logic_choice,
            }
        return None


def render_condition_list(conditions, key_prefix, metric_labels, filterable_metrics,
                          rule_by_id=None, available_rules=None, exclude_rule_id=None,
                          definitions=None):
    """Renders a saved condition chain with per-condition edit / reorder /
    remove controls, and returns (conditions, changed).

    Shared by the three places that hold a chain -- the new-rule draft, an
    existing rule's editor, and the watchlist custom-filter builder -- which
    previously each carried their own copy of a describe-and-Remove loop.
    Same consolidation as render_condition_builder (see its docstring). The
    three copies had already drifted: two printed the chain summary right
    above the list, while the rule editor printed it further up at the top
    of the expander, so it read as a description of the rule rather than of
    the list underneath. They now all show it in the same place.

    `conditions` is mutated in place and also returned. `changed` is True
    when the chain DATA differs from what was passed in, so the CALLER
    decides how to persist -- save_rules, save_market_filters, or just
    leaving it in session_state. This function never writes to disk.

    It does call st.rerun() for the two transitions that are pure UI state
    and carry no data change (entering edit mode, cancelling out of it),
    since the caller has nothing to persist for those and would only be
    forwarding a second flag back.

    Order is semantic, not cosmetic: chains evaluate left to right, so
    moving a condition across an OR changes what the rule matches. That is
    why reordering is offered at all.
    """
    if not conditions:
        return conditions, False

    editing_key = f"{key_prefix}_editing"
    editing_idx = st.session_state.get(editing_key)

    st.caption(describe_chain(conditions, metric_labels, rule_by_id))

    changed = False
    remove_idx = None
    swap = None
    for i, cond in enumerate(conditions):
        if editing_idx == i:
            with st.container(border=True):
                st.caption(f"Editing condition {i + 1} of {len(conditions)}")
                # The AND/OR joiner belongs to this condition, so it is
                # editable here rather than only at append time -- flipping
                # it used to require deleting and rebuilding the condition.
                if i == 0:
                    st.caption("First condition — joins nothing above it.")
                    edit_logic = cond.get("logic", "AND")
                else:
                    edit_logic = st.radio(
                        "Combine with the condition(s) above using", ["AND", "OR"],
                        index=0 if cond.get("logic", "AND") == "AND" else 1,
                        key=f"{key_prefix}_editlogic_{i}", horizontal=True,
                    )
                updated = render_condition_builder(
                    f"{key_prefix}_edit", list(filterable_metrics.keys()), filterable_metrics,
                    edit_logic, available_rules=available_rules,
                    exclude_rule_id=exclude_rule_id, definitions=definitions,
                    initial=cond, submit_label="💾 Save changes",
                )
                if st.button("Cancel", key=f"{key_prefix}_editcancel_{i}"):
                    # Clear on the way out as well as on the way in, or a
                    # cancelled edit's half-typed values would surface in the
                    # plain "add a condition" builder, which shares this
                    # widget-key namespace.
                    reset_builder_keys(f"{key_prefix}_edit")
                    del st.session_state[editing_key]
                    st.rerun()
                if updated:
                    # Custom filters carry a stable "id" that the builder
                    # doesn't produce; carry it across so an edit doesn't
                    # silently mint a different filter. Only "id" is
                    # preserved -- copying every unknown key would resurrect
                    # a stale metric_b when switching metric -> fixed value.
                    if "id" in cond:
                        updated["id"] = cond["id"]
                    conditions[i] = updated
                    reset_builder_keys(f"{key_prefix}_edit")
                    del st.session_state[editing_key]
                    changed = True
            continue

        c_txt, c_up, c_dn, c_ed, c_rm = st.columns([7, 0.6, 0.6, 0.8, 0.8])
        prefix = "" if i == 0 else f"**{cond.get('logic', 'AND')}**  "
        c_txt.write(f"{prefix}{describe_filter(cond, metric_labels, rule_by_id)}")
        if c_up.button("▲", key=f"{key_prefix}_up_{i}", disabled=(i == 0),
                       help="Move up"):
            swap = (i - 1, i)
        if c_dn.button("▼", key=f"{key_prefix}_dn_{i}", disabled=(i == len(conditions) - 1),
                       help="Move down"):
            swap = (i, i + 1)
        # An OR group or a Stage item (saved from the Filters panel) has no form in the single-condition builder:
        # remove and re-save it from the panel (owner, 2026-12-04).
        _composite = cond.get("type") in ("any", "stage", "wrap_scan")
        if c_ed.button("✏️", key=f"{key_prefix}_ed_{i}",
                       help="Remove and re-add to change this one" if _composite else "Edit this condition",
                       disabled=editing_idx is not None or _composite):
            reset_builder_keys(f"{key_prefix}_edit")
            st.session_state[editing_key] = i
            st.rerun()
        if c_rm.button("🗑", key=f"{key_prefix}_rm_{i}", help="Remove this condition",
                       disabled=editing_idx is not None):
            remove_idx = i

    if swap:
        a, b = swap
        conditions[a], conditions[b] = conditions[b], conditions[a]
        # The first condition's logic is never shown or evaluated, so a
        # chain that starts on an OR after a swap would silently read as
        # something the UI can't display. Normalise it.
        if conditions and conditions[0].get("logic") == "OR":
            conditions[0] = {**conditions[0], "logic": "AND"}
        changed = True
    if remove_idx is not None:
        conditions.pop(remove_idx)
        if conditions and conditions[0].get("logic") == "OR":
            conditions[0] = {**conditions[0], "logic": "AND"}
        changed = True

    return conditions, changed


QF_PLACEHOLDER = "Choose a column..."


def _qf_add_click(market, kind, metric, label):
    """The Filters panel's Add button (a callback, so it runs before the script is drawn again and may reset the
    picker's own widget state). Reads the value widgets of the column picked, appends the spec, and goes back to
    "nothing chosen"; a bad value leaves everything as it is and queues the message the panel shows."""
    ss = st.session_state
    value_keys = [f"qf_val_{market}_{label}", f"qf_side_{market}_{label}", f"qf_op_{market}_{label}", f"qf_num_{market}_{label}",
                  f"qf_wrap_{market}_{label}"]
    if kind == "wrap":
        new, err = quick_filters.make_wrap(label, metric, ss.get(value_keys[4]))
    elif kind in ("cat", "stage"):
        new, err = quick_filters.make_cat(label, metric, ss.get(value_keys[0]), kind=kind)
    elif kind == "ema":
        new, err = quick_filters.make_ema(label, metric, ss.get(value_keys[1]))
    else:
        new, err = quick_filters.make_num(label, metric, ss.get(value_keys[2]), ss.get(value_keys[3]))
    if err:
        ss[f"qf_err_{market}"] = (label, err)   # with its column: the message belongs to that pick only
        return
    ss.pop(f"qf_err_{market}", None)
    ss[f"qf_specs_{market}"] = quick_filters.normalize_joins(quick_filters.clean_specs(ss.get(f"qf_specs_{market}")) + [new])
    ss[f"qf_col_{market}"] = QF_PLACEHOLDER
    for k in value_keys:
        ss.pop(k, None)


def _qf_remove_click(market, spec_id):
    """Remove one filter. A callback, not a branch of the script: a st.rerun() part-way through the panel makes
    Streamlit treat every keyed widget drawn after it as stale, which cleared the Ticker search box below."""
    ss = st.session_state
    specs = quick_filters.clean_specs(ss.get(f"qf_specs_{market}"))
    ss[f"qf_specs_{market}"] = quick_filters.normalize_joins([s for s in specs if s.get("id") != spec_id])
    ss.pop(f"qf_join_{market}_{spec_id}", None)


def _qf_clear_click(market):
    ss = st.session_state
    for spec in quick_filters.clean_specs(ss.get(f"qf_specs_{market}")):
        ss.pop(f"qf_join_{market}_{spec['id']}", None)
    ss[f"qf_specs_{market}"] = []


def _qf_save_scan_click(market, scope):
    """The Filters panel's "Save as scan" button (a callback, like Add): the current filters become an Alert Rule
    set to Scan only, so they can be used from "Filter by Saved Scans / Alerts" on any tab and edited on the Alert
    Rules tab. The outcome is queued for the panel to show once; the filters themselves stay as they are."""
    ss = st.session_state
    from alerts import DEFAULT_DAYS
    rules = load_rules()
    specs = quick_filters.clean_specs(ss.get(f"qf_specs_{market}"))
    rule, err = quick_filters.scan_rule(
        specs, ss.get(f"qf_scanname_{market}"), scope, [r.get("name") for r in rules],
        {"type": "none", "days": list(DEFAULT_DAYS), "time_et": "21:00"},
    )
    if err:
        ss[f"qf_scanmsg_{market}"] = ("warning", err)
        return
    rules.append(rule)
    save_rules(rules)
    ss[f"qf_scanname_{market}"] = ""   # set, not popped: a popped text box keeps showing what was typed in the browser
    ss[f"qf_scanmsg_{market}"] = ("success", f'Saved scan "{rule["name"]}". It is in Filter by Saved Scans / Alerts, '
                                             "and on the Alert Rules tab.")


def render_custom_filter_builder(market, filterable_metrics, definitions=None):
    st.markdown(
        "**Custom filters** — compare any metric to another metric or a fixed value, "
        "or reference another saved alert. "
        "Add multiple conditions and chain each one with AND/OR against everything before it "
        "(e.g. cond1 AND cond2 AND cond3 OR cond4), evaluated left to right."
    )
    metric_names = list(filterable_metrics.keys())
    metric_labels = {v: k for k, v in filterable_metrics.items()}

    active_filters = get_market_filters(market)
    from alerts import load_rules as _load_rules_now
    custom_rules = _load_rules_now()
    rule_by_id_cf = {r["id"]: r for r in custom_rules}

    if active_filters:
        st.write("Active conditions:")
        active_filters, cf_changed = render_condition_list(
            active_filters, f"cf_{market}", metric_labels, filterable_metrics,
            rule_by_id=rule_by_id_cf, available_rules=custom_rules, definitions=definitions,
        )
        if cf_changed:
            save_market_filters(market, active_filters)
            st.rerun()

    st.markdown("Add a condition:" if not active_filters else "Add another condition:")
    if active_filters:
        logic_choice = st.radio(
            "Combine with the condition(s) above using", ["AND", "OR"],
            key=f"cf_logic_{market}", horizontal=True,
        )
    else:
        logic_choice = "AND"

    new_filter = render_condition_builder(f"cf_{market}", metric_names, filterable_metrics, logic_choice, available_rules=custom_rules, definitions=definitions)
    if new_filter:
        new_filter["id"] = uuid.uuid4().hex[:8]
        active_filters.append(new_filter)
        save_market_filters(market, active_filters)
        st.rerun()

    return active_filters


def build_column_defs(labels, custom_columns=None):
    """(data key, column label) for every optional (hideable) watchlist
    column, in display order, plus derived lookup dicts. Ticker/Last are
    mandatory and not included here. Shared by both market tabs (via
    render_shared_column_picker) so US and India always offer/show the
    identical set of columns. Enabled custom columns are appended at the
    end, using their stable custom_<id> key (see custom_columns.py)."""
    optional_defs = [
        ("company_name", "Company Name"),
        ("index_name", "Index"),
        ("expert_take", "Expert Take"),
        ("expert_action", "Expert Action"),
        ("conviction", "Conviction"),
        ("expert_news_backed", "Expert News?"),
        ("trend", "Trend"),
        ("ta_rules", "TA Rules"),
        ("flag", "Flag"),
        ("note", "Notes"),
        ("thesis", "Thesis"),
        ("interested_label", "Interested"),
        ("matched_alerts", "Alerts"),
        ("pct_change_1d", "% Chg"),
        ("week52_high", "52W High"),
        ("week52_low", "52W Low"),
        ("breakout_window", "Breakout Window"),
        ("week26_distance", "26WH Distance"),
        ("week52_distance", "52WH Distance"),
        ("week52_high_age", "52W High Age"),
        ("overhead_supply", "Overhead Supply"),
        ("high_5y", "5Y High"),
        ("high_5y_distance", "5Y High Distance"),
        ("data_end", "Data Thru"),
        ("ema10", labels["w_fast"]),
        ("ema20", labels["w_mid"]),
        ("ema40", labels["w_slow"]),
        ("ema10_daily", labels["d_fast"]),
        ("ema50", labels["d_mid"]),
        ("ema200", labels["d_slow"]),
        ("rsi14_daily", "RSI-D"),
        ("rsi14_weekly", "RSI-W"),
        ("rsi14_monthly", "RSI-M"),
        ("rsi12_monthly", "RSI-M (12)"),
        ("adx_weekly_14", "ADX-W"),
        ("adx_monthly_12", "ADX-M"),
        ("rs_daily", "RS-D"),
        ("rs_weekly", "RS-W"),
        ("rs_monthly", "RS-M"),
        ("vstop_weekly", "VStop-W"),
        ("vstop_weekly_14", "VStop-W (14)"),
        ("vstop_weekly_direction", "VStop Dir"),
        ("vstop_change", "VStop Weeks Ago"),
        ("gc_weeks_10_30", "10/30 W Golden Cross (weeks ago)"),
        ("volume_trend", "Vol Trend"),
        ("net_volume_10d_dir", "Net Vol 10D"),
        ("tech_uptrend_label", "Tech Uptrend"),
        ("fundamentals", "Sentiment"),
        # Stage Analysis, from the sidebar CSV upload: right after Sentiment.
        *STAGE_COLUMN_DEFS,
        ("qtr_profit_growth", "Qtr Profit Growth %"),
        ("qtr_eps_growth", "Qtr EPS Growth %"),
        ("qtr_revenue_growth", "Qtr Revenue Growth %"),
        ("ttm_profit_growth", "PAT Growth TTM %"),
        ("ttm_revenue_growth", "Revenue Growth TTM %"),
        ("reported_qtr", "Reported Qtr"),
        ("trailing_pe", "P/E (TTM)"),
        ("forward_pe", "P/E (Fwd)"),
        ("pb_ratio", "P/B"),
        ("ev_ebitda", "EV/EBITDA"),
        ("p_cashflow", "P/Cashflow"),
        ("roe", "ROE %"),
        ("cfo_op_5yr", "CFO/OP 5Y"),
        ("roce", "ROCE %"),
        ("avg_volume_10d", "Vol 10D"),
        ("avg_volume_20d", "Vol 20D"),
        ("avg_volume_100d", "Vol 100D"),
        ("rel_ret_1d_index", "1D Ret vs Index"),
        ("rel_ret_1w_index", "1W Ret vs Index"),
        ("rel_ret_1m_index", "1M Ret vs Index"),
        ("rel_ret_6m_index", "6M Ret vs Index"),
        ("perf_1w", "Perf 1W %"),
        ("perf_ytd", "Perf YTD %"),
        ("perf_1m", "Perf 1M %"),
        ("perf_3m", "Perf 3M %"),
        ("perf_6m", "Perf 6M %"),
        ("perf_1y", "Perf 1Y %"),
        ("perf_3y", "Perf 3Y %"),
    ]
    from stock_data import load_settings
    if not load_settings().get("show_fundamental_columns", True):
        optional_defs = [(k, lbl) for k, lbl in optional_defs if k not in FUNDAMENTAL_COLUMN_KEYS]
    _builtin_labels = {lbl for _, lbl in optional_defs}
    for col in (custom_columns if custom_columns is not None else load_custom_columns()):
        # Same guard as get_all_filterable_metrics: a hand-edited clashing name
        # must not take over a built-in column's label.
        if col.get("enabled", True) and col["name"] not in _builtin_labels:
            optional_defs.append((column_key(col), col["name"]))
    label_by_key = dict(optional_defs)
    key_by_label = {lbl: k for k, lbl in optional_defs}
    all_labels = list(label_by_key.values())
    # Raw 10D/20D/100D volume are hidden by default (Vol Trend already
    # summarizes them); Flag and Invested are personal annotations shown
    # via the ticker-flag marker/watchlist editor already, so they're
    # opt-in here too; the breakout trio are primarily alert/scan inputs
    # (and 52WH Distance duplicates the "% Off 52W High" custom column with
    # the opposite sign), so they're offered in the picker but stay off
    # until asked for; everything else shows by default.
    #
    # The scan-driven family (5Y High pair, ADX, RSI-M (12), VStop-W (14),
    # the relative-return pair, the TTM growth pair) follows the same rule:
    # each exists to back a specific external scan rule, and defaulting nine
    # more columns on would push the table sideways for everyone who never
    # runs those scans.
    # Expert Action is the label the Expert Take cell already shows: here to filter on, not to repeat.
    default_hidden = {"Expert Action", "Vol 10D", "Vol 20D", "Vol 100D", "Flag", "Interested",
                      "Breakout Window", "26WH Distance", "52WH Distance", "52W High Age",
                      "Overhead Supply",
                      "5Y High", "5Y High Distance", "ADX-W", "ADX-M", "RSI-M (12)",
                      "VStop-W (14)", "1M Ret vs Index", "6M Ret vs Index",
                      "PAT Growth TTM %", "Revenue Growth TTM %"} | STAGE_HIDDEN_LABELS
    default_visible = [lbl for lbl in all_labels if lbl not in default_hidden]
    return optional_defs, label_by_key, key_by_label, all_labels, default_visible


# CATEGORICAL_METRICS declares every categorical best-first EXCEPT flag, whose
# list is FLAG_CHOICES -- the order the flag PICKER offers colors in, not a
# ranking. Taken literally it made Flag the one column where "Top→Bottom" put
# the worst value first, so you had to invert Flag alone to line it up with
# every other column. Ranked here instead: good, watch, bad, then Blue, which
# carries no good/bad meaning at all.
CATEGORY_ORDER_DEFAULTS = {
    "flag": ["Green", "Yellow", "Red", "Blue"],
}


def load_category_order():
    """{field: [values, best-first]} for every categorical metric.

    CATEGORICAL_METRICS (filters.py) supplies the defaults -- it already
    declares most of these in a meaningful order (trend runs Strong Uptrend
    -> Strong Downtrend, sentiment Positive -> Unknown), with
    CATEGORY_ORDER_DEFAULTS overriding the ones it doesn't -- and anything
    the user has dragged in the sidebar panel wins over both. Merging rather
    than replacing means a categorical metric added later gets a sensible
    ranking with nobody having to touch saved prefs.

    Only values still declared in CATEGORICAL_METRICS survive from the saved
    order, with any newly-declared ones appended, so renaming a category can't
    strand a dead entry at the top of the ranking.
    """
    saved = load_column_prefs_full().get("category_order") or {}
    out = {}
    for field, values in CATEGORICAL_METRICS.items():
        defaults = CATEGORY_ORDER_DEFAULTS.get(field, values)
        chosen = [v for v in saved.get(field, []) if v in defaults]
        out[field] = chosen + [v for v in defaults if v not in chosen]
    return out


def _rank_index(rank, value):
    """Position of `value` within `rank`, case-insensitively.

    Two behaviours worth stating:
      - An unranked value returns len(rank), so it sorts AFTER everything
        ranked but still ahead of rows where the field is missing entirely
        (apply_sort pins those to the very end regardless of direction).
      - Yes/No rankings accept the numeric and boolean forms the row actually
        carries -- Tech Uptrend is stored 0/1 and Interested as a bool, so
        neither would ever match a "Yes"/"No" string. Keyed off the rank
        list's own contents rather than a hardcoded field list, so another
        Yes/No metric works without being registered anywhere.
    """
    lowered = [str(v).strip().lower() for v in rank]
    if isinstance(value, (bool, int, float)) and not isinstance(value, str) and set(lowered) == {"yes", "no"}:
        value = "Yes" if value else "No"
    try:
        return lowered.index(str(value).strip().lower())
    except ValueError:
        return len(rank)


def apply_sort(rows, sort_field, ascending, rank=None):
    """Sorts `rows` (list of raw row dicts, BEFORE they become a DataFrame)
    by `sort_field`. Missing values (None, "", or NaN) always sort to the
    end regardless of direction -- the usual spreadsheet convention --
    rather than clustering at the front on a descending sort. This is the
    practical stand-in for 'click a column header to sort' -- see
    render_sort_control's docstring for why a literal header-click
    isn't feasible with this table.

    `rank` is an ordered list of values for a categorical field, in which
    case rows sort by position in that list instead of alphabetically --
    alphabetical is actively wrong for these (Trend would run Downtrend,
    Strong Downtrend, Strong Uptrend, Uptrend, which means nothing)."""
    if not sort_field:
        return rows

    def is_missing(v):
        if sort_field == "reported_qtr" and v not in (None, "") and _quarter_sort_key(v) is None:
            return True   # unparseable quarter label: last in BOTH directions, like a blank
        return v is None or v == "" or (isinstance(v, float) and pd.isna(v))

    present = [r for r in rows if not is_missing(r.get(sort_field))]
    missing = [r for r in rows if is_missing(r.get(sort_field))]

    def keyfn(r):
        v = r[sort_field]
        if rank:
            return _rank_index(rank, v)
        if sort_field == "reported_qtr":
            return _quarter_sort_key(v)   # unparseable labels were routed to `missing` above
        return v.lower() if isinstance(v, str) else v

    return sorted(present, key=keyfn, reverse=not ascending) + missing


def apply_sort_levels(rows, levels, ranks=None):
    """Multi-key sort: apply_sort is already a stable sort, so chaining it
    once per level in REVERSE priority order (lowest-priority key first,
    highest-priority key last) produces correct multi-key ordering without
    any new sort logic -- each later pass only reorders rows that tied on
    every higher-priority key so far, exactly the semantics 'Sort by X,
    then by Y' implies. `levels` is a list of (sort_field, ascending)
    tuples in priority order; an empty list is a no-op.

    `ranks` is {field: ordered values} (see load_category_order); a field
    without an entry sorts naturally."""
    ranks = load_category_order() if ranks is None else ranks
    for sort_field, ascending in reversed(levels):
        if sort_field == "expert_take":
            # The cell shows the label ("Accumulate · Add"), the field holds only its first word: order the labels
            # first, so Add comes above the Waits instead of all of them mixed together.
            rows = apply_sort(rows, "expert_action", ascending, rank=ranks.get("expert_action"))
        rows = apply_sort(rows, sort_field, ascending, rank=ranks.get(sort_field))
    return rows


_SORT_LEVELS = 6

# Direction labels per field kind. The stored/canonical value is ALWAYS the
# arrow -- these are display-only, applied through the selectbox's format_func.
# That's deliberate: saved prefs, DEFAULT_SORT and the `dir == "↑"` ascending
# test all keep working untouched, with no migration and no chance of a saved
# "↑" failing to match a relabelled option.
DIR_LABELS = {
    "number": {"↑": "↑", "↓": "↓"},
    "text": {"↑": "A-Z", "↓": "Z-A"},
    "date": {"↑": "Old→New", "↓": "New→Old"},
    # Categorical columns sort by your ranking (see load_category_order), so
    # A-Z would be a lie -- "top" is whatever sits first in the drag list.
    "rank": {"↑": "Top→Bottom", "↓": "Bottom→Top"},
}
_DATE_SHAPES = (re.compile(r"^\d{4}-\d{2}-\d{2}$"), re.compile(r"^Q[1-4] \d{4}$"),
                re.compile(r"^Q[1-4] FY\d{2}$"))
_QTR_CAL = re.compile(r"^Q([1-4]) (\d{4})$")
_QTR_FY = re.compile(r"^Q([1-4]) FY(\d{2})$")


def _quarter_sort_key(value):
    """(year, calendar quarter) for a Reported Qtr label, or None.

    Two label families exist (stock_data's reported_qtr): US listings get
    calendar "Q2 2026"; Indian listings get fiscal "Q1 FY27", where FY27 runs
    Apr 2026 - Mar 2027, so Q1 FY27 is Apr-Jun 2026 = calendar (2026, 2) and
    Q4 FY27 is Jan-Mar 2027 = (2027, 1). These used to sort as plain strings,
    which is not chronological across a year ("Q1 2026" < "Q4 2025") and
    interleaves the two families arbitrarily ("Q1 FY27" between "Q1 2026" and
    "Q2 2026")."""
    text = str(value).strip()
    m = _QTR_CAL.match(text)
    if m:
        return int(m.group(2)), int(m.group(1))
    m = _QTR_FY.match(text)
    if m:
        q, fy_end = int(m.group(1)), 2000 + int(m.group(2))
        return (fy_end, 1) if q == 4 else (fy_end - 1, q + 1)
    return None


def _metric_kind(field, sample_rows):
    """"rank" | "number" | "text" | "date" for one sortable field.

    "rank" wins outright for any categorical metric -- its order is the one
    you defined, not the one its values happen to spell. The rest is inferred
    from the first non-empty value the field actually holds.

    Inferred rather than read off a hand-maintained list on purpose: such a
    list goes stale the moment a column is added (exactly how 14 columns ended
    up unfilterable), and inference covers user-defined custom columns for
    free. Dates are recognised by SHAPE -- they're stored as strings and sort
    lexicographically, which for ISO dates and "Qn YYYY" is precisely
    chronological, so they deserve chronological wording rather than A-Z.

    A field with no value anywhere in the sample falls back to "number", the
    same arrows the control has always shown.
    """
    if field in CATEGORICAL_METRICS:
        return "rank"
    for row in sample_rows:
        val = row.get(field)
        if val is None or val == "":
            continue
        if not isinstance(val, str):
            return "number"
        return "date" if any(p.match(val) for p in _DATE_SHAPES) else "text"
    return "number"


def _sort_label_to_field(sort_label, key_by_label):
    # "Interested" resolves to the raw boolean field ("interested"), not the
    # display key ("interested_label") key_by_label would otherwise give --
    # apply_sort operates on the row dict, which only ever carries the raw
    # field, same reasoning as Ticker/Company Name/Index/Last below.
    return {
        "Ticker": "ticker",
        "Company Name": "company_name",
        "Index": "index_name",
        "Last": "last_close",
        "Interested": "interested",
        # Same key-differs-from-column case: the column is tech_uptrend_label
        # (a tooltip-wrapped display string built after filtering), the
        # sortable value is the raw 0/1 tech_uptrend on the row.
        "Tech Uptrend": "tech_uptrend",
        # Sentiment's column key is "fundamentals", whose raw_df cell is a
        # <details> HTML block, not a sortable value -- the sortable form is
        # the plain verdict string attached to the row as "sentiment".
        "Sentiment": "sentiment",
        # Same shape again: the COLUMN is vstop_change, a display string built
        # after filtering (hence its exclusion from the sort options), while the
        # sortable value is the raw week count already on the row. Without this
        # bridge the label resolved to the display key, so the only sort option
        # for it had to be dropped -- leaving a metric that is filterable but
        # could not be sorted at all.
        "VStop Weeks Ago": "vstop_weekly_weeks_since_change",
        # Scans is a list of names, which has no order worth sorting by: sorting it sorts by how many
        # there are, the same number the Scan Count column holds.
        "Scans": "scan_count",
        # The TheWrap lists likewise sort by how many (2026-12-19).
        "Wrap Scans": "wrap_match_count",
        "Wrap Extra Scans": "wrap_extra_count",
        "Wrap Warnings": "wrap_warning_count",
    }.get(sort_label) or key_by_label.get(sort_label)


# Where every watchlist starts before you touch its sort control, as display
# labels (resolved through _sort_label_to_field, so they survive a column being
# renamed). Was a single global setting shared by all tabs; each tab now keeps
# its own, and this is what an untouched one falls back to.
DEFAULT_SORT = [("Index", "↑"), ("Data Thru", "↓"), ("% Chg", "↓")]


def _sort_pref_keys(market, i):
    """(field_pref_key, dir_pref_key) in column_prefs.json for one market's
    level `i`. Namespaced by market -- the un-namespaced sort_by_{i} /
    sort_dir_{i} keys are the retired global setting, left on disk but no
    longer read, since their values are exactly what DEFAULT_SORT reproduces."""
    return f"sort_by_{market}_{i}", f"sort_dir_{market}_{i}"


def saved_sort_levels(market, key_by_label):
    """This market's sort as [(row_field, ascending)], read straight from
    column_prefs.json -- no widgets, so EVERY tab can call it on every run,
    not just whichever one is on screen. The sidebar control below renders
    only for the active tab, but all seven tabs still have to sort their own
    table on the same pass.

    Levels stop at the first "(default order)"/"(none)", matching the control's
    own gating: a tie-breaker under an unset level would just be a confusingly
    labelled primary key."""
    prefs = load_column_prefs_full()
    levels = []
    for i in range(1, _SORT_LEVELS + 1):
        field_pref, dir_pref = _sort_pref_keys(market, i)
        default_label, default_dir = (
            DEFAULT_SORT[i - 1] if i <= len(DEFAULT_SORT) else ("(none)", "↑")
        )
        sort_label = prefs.get(field_pref, default_label)
        sort_dir = prefs.get(dir_pref, default_dir)
        if sort_label in ("(default order)", "(none)", None):
            break
        sort_field = _sort_label_to_field(sort_label, key_by_label)
        if sort_field:
            levels.append((sort_field, sort_dir == "↑"))
    return levels


def render_sort_control(market, market_label, label_by_key, key_by_label, sample_rows=(), other_tabs=()):
    """'Sort by' control for ONE watchlist, sidebar, always visible (not
    tucked into an expander -- used often enough to want one click, not two).

    Rendered only for the tab you're looking at, and it edits only that tab's
    saved sort. It used to be one global setting applied identically to every
    tab, which meant an ordering that suited the India watchlist was forced on
    the US one too. Widget keys carry the market, so switching tabs
    instantiates a different widget set rather than re-pointing one -- which
    also sidesteps the force-write-into-session_state hazard described in
    render_shared_column_picker's docstring, since only one market's widgets
    ever exist on a given run.

    True click-on-column-header sorting isn't feasible with the current
    table: it's rendered as a static HTML block (via st.markdown, needed
    for the sticky header/frozen ticker column -- see sticky_header_html's
    docstring) and Streamlit's markdown renderer strips <script>/<style>
    tags outright even with unsafe_allow_html=True, so there's no way to
    attach a client-side click handler to a <th>. This dropdown gives the
    same practical outcome -- sort the whole table by up to 3 columns at
    once, in priority order -- without rearchitecting the table onto a
    JS-executing surface (e.g. st.iframe), which would mean giving up the
    dynamic page-filling height that took real effort to get right (see
    'Make watchlist tables fill page height with sticky header' in the
    project history) since iframes need a fixed height.

    Returns a list of up to _SORT_LEVELS (6) (sort_field_key, ascending)
    tuples, in priority order (empty list = no sort, i.e. raw list order).
    Level 1 is the primary key and offers "(default order)"; the rest are optional
    tie-breakers and offer "(none)", each only shown once the level above
    it has a real column chosen."""
    # matched_alerts (Alerts) and vstop_change (VStop Weeks Ago) are computed
    # AFTER filtering, inside render_market_tab, so they aren't on the raw row
    # dict at sort time -- excluded rather than silently sorting wrong (or
    # crashing on a missing key).
    #
    # fundamentals (Sentiment) and tech_uptrend_label (Tech Uptrend) USED to
    # belong here for the same reason. Both now sort off a raw field that IS
    # on the row -- "sentiment" and "tech_uptrend" respectively -- reached
    # through _sort_label_to_field's key-differs-from-column cases, so only
    # their display cells are built late, not their sortable values.
    sort_labels = ["Ticker", "Company Name", "Index", "Last"] + [
        lbl for key, lbl in label_by_key.items()
        # vstop_change is no longer excluded: _sort_label_to_field maps its label
        # to the raw row field, the way Sentiment and Tech Uptrend already work.
        if key not in ("matched_alerts", "company_name", "index_name")
    ]

    prefs = load_column_prefs_full()
    st.sidebar.caption(f"Sort — {market_label}")
    levels = []
    for i in range(1, _SORT_LEVELS + 1):
        field_key = f"sort_field_{market}_{i}"
        dir_key = f"sort_dir_{market}_{i}"
        field_pref, dir_pref = _sort_pref_keys(market, i)
        empty_option = "(default order)" if i == 1 else "(none)"
        options = [empty_option] + sort_labels
        default_label, default_dir = (
            DEFAULT_SORT[i - 1] if i <= len(DEFAULT_SORT) else (empty_option, "↑")
        )
        # What the saved prefs say the widgets should show. A saved label that is
        # not an option right now (fundamental columns hidden, an EMA period
        # changed, a custom column renamed) shows as the empty option, but the
        # saved pref is left alone. The widget used to be seeded with the empty
        # option and that was written straight back below, so hiding the
        # fundamental columns erased a saved "Sentiment" sort for good (found
        # 2026-11-22). Now prefs are written only when the user CHANGED a widget,
        # judged against the value it was seeded with (`_seed_*`), which also
        # stops a first visit writing the defaults to column_prefs.json -- a
        # commit nobody asked for.
        saved = prefs.get(field_pref, default_label) or empty_option
        pref_label = saved if saved in options else empty_option
        pref_dir = prefs.get(dir_pref, default_dir) or "↑"
        field_seed, dir_seed = f"_seed_{field_key}", f"_seed_{dir_key}"
        # Re-seed when the widget is new, or still shows what it was seeded with
        # while the prefs now say something else (the saved label became an
        # option again, or another device's sort was pulled in).
        if (field_key not in st.session_state
                or (st.session_state[field_key] == st.session_state.get(field_seed)
                    and pref_label != st.session_state.get(field_seed))):
            st.session_state[field_key] = pref_label
            st.session_state[field_seed] = pref_label
        if (dir_key not in st.session_state
                or (st.session_state[dir_key] == st.session_state.get(dir_seed)
                    and pref_dir != st.session_state.get(dir_seed))):
            st.session_state[dir_key] = pref_dir
            st.session_state[dir_seed] = pref_dir

        # A tie-breaker level only makes sense once the level above it is
        # actually sorting on something -- otherwise it's a lower-priority
        # key with nothing above it to break ties for, which is just level 1
        # under a confusing label.
        if i > 1 and not levels:
            break

        # [3, 2] rather than [3, 1]: the direction box now has to fit
        # "Old→New", not just a single arrow.
        sc1, sc2 = st.sidebar.columns([3, 2])
        label = "Sort by" if i == 1 else "Then by"
        sort_label = sc1.selectbox(label, options, key=field_key)
        # Labels follow the chosen column's type -- ↑/↓ reads fine for % Chg
        # but says nothing about Company Name. Options stay the canonical
        # arrows; only the rendering changes (see DIR_LABELS).
        kind = _metric_kind(_sort_label_to_field(sort_label, key_by_label), sample_rows)
        sort_dir = sc2.selectbox(
            "Dir", ["↑", "↓"], key=dir_key,
            format_func=lambda d, _k=kind: DIR_LABELS[_k][d],
            label_visibility="collapsed" if i > 1 else "visible",
        )
        ascending = sort_dir == "↑"

        if (sort_label != st.session_state.get(field_seed)
                or sort_dir != st.session_state.get(dir_seed)):
            update_column_prefs(field_pref, sort_label)
            update_column_prefs(dir_pref, sort_dir)
            st.session_state[field_seed] = sort_label
            st.session_state[dir_seed] = sort_dir

        if sort_label == empty_option:
            break
        sort_field = _sort_label_to_field(sort_label, key_by_label)
        if sort_field:
            levels.append((sort_field, ascending))

    _render_copy_sort_from(market, other_tabs)
    return levels


def _render_copy_sort_from(market, other_tabs):
    """"Copy sort from <tab>" -- lifts another tab's whole sort setup into
    this one, instead of re-picking six levels and six directions by hand.

    Two-step (pick, then press Copy) on purpose: a one-click dropdown would
    overwrite the sort you're looking at the moment you browsed the list.
    """
    if not other_tabs:
        return
    st.sidebar.markdown("---")
    labels = [lbl for lbl, _ in other_tabs]
    by_label = dict(other_tabs)
    cc1, cc2 = st.sidebar.columns([3, 2])
    source_label = cc1.selectbox("Copy sort from", labels, key=f"copy_sort_src_{market}")
    if not cc2.button("Copy", key=f"copy_sort_btn_{market}", width="stretch"):
        return

    source = by_label[source_label]
    prefs = load_column_prefs_full()
    for i in range(1, _SORT_LEVELS + 1):
        src_field, src_dir = _sort_pref_keys(source, i)
        dst_field, dst_dir = _sort_pref_keys(market, i)
        default_label, default_dir = (
            DEFAULT_SORT[i - 1] if i <= len(DEFAULT_SORT) else ("(none)" if i > 1 else "(default order)", "↑")
        )
        update_column_prefs(dst_field, prefs.get(src_field, default_label))
        update_column_prefs(dst_dir, prefs.get(src_dir, default_dir))
        # The widgets only seed themselves from prefs when their session_state
        # entry is ABSENT, so leaving these behind would re-render the old
        # values and write them straight back over the copy.
        st.session_state.pop(f"sort_field_{market}_{i}", None)
        st.session_state.pop(f"sort_dir_{market}_{i}", None)
    st.toast(f"Copied sort from {source_label}.")
    st.rerun()


def render_shared_column_picker(labels, active_market=None, active_market_label=None, sample_rows=(), other_tabs=()):
    """Single 'Columns to show / reorder' control, rendered ONCE (in the
    sidebar) and shared by both the US and India watchlist tables, so
    picking/reordering columns always applies to both.

    Columns stay shared; SORT does not. `active_market` is the tab currently on
    screen -- its sort control is rendered here, above the column picker, and
    edits only that tab's saved order. Pass None for a tab with no table (News,
    Alert Rules) and no sort control is drawn at all.

    This used to be two separate widgets (one per tab) kept in sync by
    force-writing the shared value into each widget's session_state before
    it was instantiated -- that turns out to be unreliable in Streamlit:
    doing that write on the SAME render where the user just interacted with
    THAT widget silently clobbers their pending change before the widget
    ever sees it (confirmed empirically, not just suspected). A single
    shared widget sidesteps the problem entirely rather than working around
    it. Returns (visible_keys, label_by_key, key_by_label)."""
    custom_columns = load_custom_columns()
    optional_defs, label_by_key, key_by_label, all_labels, default_visible = build_column_defs(labels, custom_columns)
    # Columns no stock has a value for: the ones only the other Stage Analysis export fills (owner, 2027-01-01: 13 TheWrap
    # columns went empty with the new weekly file). Left out of the sort, the picker and the table, but never out of the
    # saved order (with_parked), so an upload that fills them brings each back where it was.
    unused = unused_stage_columns(load_stage_analysis())

    if active_market:
        # Each sidebar panel is contained on its own (see _Contained): one that
        # raises shows an error in the sidebar, and the tabs still render.
        with _Contained("The sort control", st.sidebar):
            render_sort_control(active_market, active_market_label or active_market,
                                {k: lbl for k, lbl in label_by_key.items() if k not in unused},
                                {lbl: k for lbl, k in key_by_label.items() if k not in unused}, sample_rows, other_tabs)

    SHARED_ORDER_KEY = "shared_col_order"
    # Contained like the panels below; a failure here falls back to the default
    # column set (see the return).
    with _Contained("Columns to show / reorder", st.sidebar):
        if SHARED_ORDER_KEY not in st.session_state:
            # Saved preference (column_prefs.json) wins if present -- this is
            # what makes a layout chosen once, then pushed to GitHub, show up
            # identically for anyone who opens the app (including a fresh
            # session on the deployed instance), instead of only ever living in
            # that one browser session's memory.
            saved_order = load_column_prefs()
            if saved_order:
                st.session_state[SHARED_ORDER_KEY] = saved_order
            else:
                st.session_state[SHARED_ORDER_KEY] = [key_by_label[lbl] for lbl in default_visible]
                # Write the file immediately so it always exists after the app's
                # very first render -- push_all_config (the GitHub push button)
                # fails the WHOLE atomic push if any targeted file is missing,
                # so column_prefs.json can't be allowed to only appear lazily
                # after the user first touches the picker.
                save_column_prefs(st.session_state[SHARED_ORDER_KEY])
        # Drop any keys that no longer exist (e.g. a future app update renames
        # or removes a column) so stale saved state can't crash the lookup below.
        st.session_state[SHARED_ORDER_KEY] = [k for k in st.session_state[SHARED_ORDER_KEY] if k in label_by_key]

        # Ensure every fundamental column (Sentiment, Qtr Profit/Revenue Growth %)
        # is present in the active order if missing -- e.g. a saved
        # column_prefs.json from before these columns existed, or before the
        # "Show fundamental columns" toggle was last turned on, would otherwise
        # never surface them even though they're now available in label_by_key.
        # Skipped for any key currently toggled off (it won't be in label_by_key
        # in that case -- nothing to force back in).
        # Iterate in optional_defs order (not the set) so multiple new fundamental
        # columns are inserted in the correct sequence (sets have no guaranteed order).
        #
        # Restricted to columns that are VISIBLE by default. A saved order is the
        # visible-column list, so force-inserting here turns a column on in every
        # existing layout -- which is right for a genuinely new everyday column,
        # but wrong for a fundamental that ships hidden on purpose (PAT/Revenue
        # Growth TTM are scan inputs, and blank on any ticker whose data source
        # doesn't reach back eight quarters). Without this filter, declaring such
        # a column in FUNDAMENTAL_COLUMN_KEYS silently overrides default_hidden.
        fund_keys_in_order = [k for k, lbl in optional_defs
                              if k in FUNDAMENTAL_COLUMN_KEYS and lbl in default_visible]
        inserted = False
        for fund_key in fund_keys_in_order:
            if fund_key in label_by_key and fund_key not in st.session_state[SHARED_ORDER_KEY]:
                order = st.session_state[SHARED_ORDER_KEY]
                # Land the new column in its declared optional_defs position rather
                # than at the end of the fundamental group: sit it right after the
                # nearest fundamental column that already precedes it in
                # optional_defs. That keeps siblings together (Qtr EPS Growth %
                # belongs beside Qtr Profit Growth %, not eight slots away after
                # ROE %). Falls back to the end of the group when no such
                # predecessor is on screen.
                preceding = [k for k in fund_keys_in_order[:fund_keys_in_order.index(fund_key)]
                             if k in order]
                fund_positions = [order.index(k) for k in FUNDAMENTAL_COLUMN_KEYS if k in order]
                if preceding:
                    idx = order.index(preceding[-1])
                elif fund_positions:
                    idx = max(fund_positions)
                elif "tech_uptrend_label" in order:
                    idx = order.index("tech_uptrend_label")
                else:
                    order.append(fund_key)
                    inserted = True
                    continue
                order.insert(idx + 1, fund_key)
                inserted = True

        if inserted:
            save_column_prefs(st.session_state[SHARED_ORDER_KEY])

        # The Stage Analysis columns: a saved order is the list of VISIBLE columns, so a
        # layout saved before they existed would never show them. Placed once, right
        # after Sentiment, and recorded in column_prefs.json -- unlike the fundamentals
        # loop above, which re-adds a column on every run, this one must not bring back
        # a column that was hidden on purpose afterwards.
        _prefs_now = load_column_prefs_full()
        if not _prefs_now.get("stage_columns_added"):
            order = st.session_state[SHARED_ORDER_KEY]
            at = order.index("fundamentals") + 1 if "fundamentals" in order else len(order)
            for key in STAGE_VISIBLE_KEYS:
                if key in label_by_key and key not in order:
                    order.insert(at, key)
                    at += 1
            _prefs_now["order"] = order
            _prefs_now["stage_columns_added"] = True
            atomic_write_json(COLUMN_PREFS_FILE, _prefs_now)
        # Stage Vol (2026-11-05) came after the four above, so a layout saved with them lacks
        # it. Same rule: placed once, right after PEAD (or the last Stage column shown), and
        # recorded, so hiding it afterwards sticks.
        if not _prefs_now.get("stage_vol_added"):
            order = st.session_state[SHARED_ORDER_KEY]
            if "stage_vol" in label_by_key and "stage_vol" not in order:
                anchors = [order.index(k) for k in ("pead", "cheat_entry", "stage_mom", "stage") if k in order]
                order.insert((anchors[0] + 1) if anchors else len(order), "stage_vol")
            _prefs_now["order"] = order
            _prefs_now["stage_vol_added"] = True
            atomic_write_json(COLUMN_PREFS_FILE, _prefs_now)

        # The six export columns of 2026-11-29 (Scans ... Prev Mgmt) came after Stage Vol, so a layout saved
        # before them lacks them. Same rule as Stage Vol: placed once, in order, right after it (or the last
        # Stage column shown), and recorded, so hiding one afterwards sticks.
        if not _prefs_now.get("stage_export_columns_added"):
            order = st.session_state[SHARED_ORDER_KEY]
            at = None
            for _anchor in ("stage_vol", "pead", "cheat_entry", "stage_mom", "stage"):
                if _anchor in order:
                    at = order.index(_anchor) + 1
                    break
            at = len(order) if at is None else at
            for _key in EXPORT_COLUMN_KEYS:
                if _key in label_by_key and _key not in order:
                    order.insert(at, _key)
                    at += 1
            _prefs_now["order"] = order
            _prefs_now["stage_export_columns_added"] = True
            atomic_write_json(COLUMN_PREFS_FILE, _prefs_now)

        # The six analyst-target columns (2026-12-09: Target Avg ... Target Upside %) came after Prev Mgmt, so a layout
        # saved before them lacks them. Same rule as the six above: placed once, in order, right after Prev Mgmt (else
        # after the last export column shown, else Stage Vol), and recorded, so hiding one afterwards sticks.
        if not _prefs_now.get("analyst_target_columns_added"):
            order = st.session_state[SHARED_ORDER_KEY]
            at = None
            for _anchor in ("prev_mgmt", "prev_result", "curr_mgmt", "curr_result", "scan_count", "scans", "stage_vol",
                            "pead", "cheat_entry", "stage_mom", "stage"):
                if _anchor in order:
                    at = order.index(_anchor) + 1
                    break
            at = len(order) if at is None else at
            for _key in TARGET_COLUMN_KEYS:
                if _key in label_by_key and _key not in order:
                    order.insert(at, _key)
                    at += 1
            _prefs_now["order"] = order
            _prefs_now["analyst_target_columns_added"] = True
            atomic_write_json(COLUMN_PREFS_FILE, _prefs_now)

        # Strength Scans (2026-11-29): placed once, right after Scan Count (else after Scans, else at the end), and
        # recorded, so a layout saved before it gets it and hiding it afterwards sticks.
        if not _prefs_now.get("strength_scans_added"):
            order = st.session_state[SHARED_ORDER_KEY]
            if "strength_scans" in label_by_key and "strength_scans" not in order:
                _anchor = next((k for k in ("scan_count", "scans") if k in order), None)
                order.insert(order.index(_anchor) + 1 if _anchor else len(order), "strength_scans")
            _prefs_now["order"] = order
            _prefs_now["strength_scans_added"] = True
            atomic_write_json(COLUMN_PREFS_FILE, _prefs_now)

        # Conviction (2026-11-29): placed once, right after Expert Take (else at the end), and recorded, so a
        # layout saved before it gets it and hiding it afterwards sticks.
        if not _prefs_now.get("conviction_added"):
            order = st.session_state[SHARED_ORDER_KEY]
            if "conviction" in label_by_key and "conviction" not in order:
                order.insert(order.index("expert_take") + 1 if "expert_take" in order else len(order), "conviction")
            _prefs_now["order"] = order
            _prefs_now["conviction_added"] = True
            atomic_write_json(COLUMN_PREFS_FILE, _prefs_now)

        # Thesis (owner, 2026-12-20): placed once, right after Notes (else at the end), and recorded, so a layout
        # saved before it gets it and hiding it afterwards sticks. The flag is NOT "thesis_added": a Thesis change
        # that was live for a few hours on 2026-12-19 and then reverted wrote that flag, the reverted code's next
        # save dropped the column from the order and kept the flag, so the placement was skipped and the owner's
        # layout had no Thesis column (found 2026-12-20). A one-time flag name is never reused.
        if not _prefs_now.get("thesis_122026_added"):
            order = st.session_state[SHARED_ORDER_KEY]
            if "thesis" in label_by_key and "thesis" not in order:
                order.insert(order.index("note") + 1 if "note" in order else len(order), "thesis")
            _prefs_now["order"] = order
            _prefs_now["thesis_122026_added"] = True
            atomic_write_json(COLUMN_PREFS_FILE, _prefs_now)

        # The owner's layout (2026-12-20, column_layout.py): the verdict and Stage columns first, then the agreed
        # groups, six repeat columns hidden. Applied ONCE and recorded, like the placements above, so a column moved
        # or hidden afterwards stays put. Runs last, so the one-time placements above cannot undo it.
        if not _prefs_now.get(LAYOUT_FLAG):
            st.session_state[SHARED_ORDER_KEY] = reorder_columns(st.session_state[SHARED_ORDER_KEY], key_by_label)
            _prefs_now["order"] = st.session_state[SHARED_ORDER_KEY]
            _prefs_now[LAYOUT_FLAG] = True
            atomic_write_json(COLUMN_PREFS_FILE, _prefs_now)

        with st.sidebar.expander("Columns to show / reorder", expanded=False):
            st.caption(
                "Applies to both the US and India tables. Ticker and Last always show first. "
                "Saved to column_prefs.json and pushed to the data repo automatically."
            )
            from stock_data import load_settings
            fund_settings = load_settings()
            show_fundamentals = st.checkbox(
                "Show fundamental columns (Sentiment, Qtr Profit/Revenue Growth %)",
                value=fund_settings.get("show_fundamental_columns", True),
                key="show_fundamental_columns_toggle",
                help="Turn off to hide all fundamental-data columns at once, instead of unchecking them individually below.",
            )
            if show_fundamentals != fund_settings.get("show_fundamental_columns", True):
                _set_show_fundamentals(show_fundamentals)

            current_labels = [label_by_key[k] for k in st.session_state[SHARED_ORDER_KEY]
                              if k in label_by_key and k not in unused]
            # sha1, not the builtin hash(): that is salted per process, so the key
            # changed on every container restart. The key still changes whenever
            # the ORDER does, which is what re-seeds the widget from the new order.
            _order_digest = hashlib.sha1("\x1f".join(st.session_state[SHARED_ORDER_KEY]).encode()).hexdigest()[:12]
            multiselect_key = f"shared_col_multiselect_{_order_digest}"
            visible_labels = st.multiselect(
                "Columns to show", options=[lbl for lbl in all_labels if key_by_label[lbl] not in unused],
                default=current_labels, key=multiselect_key
            )
            selected_keys = [key_by_label[lbl] for lbl in visible_labels if lbl in key_by_label]

            # Keep the existing order for columns that are still selected,
            # append any newly-selected ones at the end, drop deselected ones.
            order = [k for k in st.session_state[SHARED_ORDER_KEY] if k in selected_keys]
            for k in selected_keys:
                if k not in order:
                    order.append(k)
            to_save = with_parked(order, st.session_state[SHARED_ORDER_KEY], unused)
            if to_save != st.session_state[SHARED_ORDER_KEY]:
                st.session_state[SHARED_ORDER_KEY] = to_save
                save_column_prefs(to_save)

            if order:
                st.caption("Drag to reorder (top = leftmost column in the table):")
                # Key intentionally depends on the SET of selected columns, not
                # their order -- streamlit_sortables keeps its own internal drag
                # state pinned to a fixed key, so pure reordering (same set,
                # different order) needs a stable key to feel like a normal
                # controlled widget. But if the set changes (a column added or
                # removed via the multiselect above), we WANT a clean remount
                # with the fresh item list rather than stale internal state, so
                # the key is derived from the sorted set of item labels.
                sortable_key = "shared_col_sortable_" + "|".join(sorted(order))
                sorted_labels = sort_items(
                    [label_by_key[k] for k in order],
                    direction="vertical",
                    key=sortable_key,
                )
                new_order = [key_by_label[lbl] for lbl in sorted_labels if lbl in key_by_label]
                if new_order and new_order != order:
                    st.session_state[SHARED_ORDER_KEY] = with_parked(new_order, to_save, unused)
                    save_column_prefs(st.session_state[SHARED_ORDER_KEY])
                    st.rerun()

    with _Contained("Category sort order", st.sidebar):
        render_category_order_manager(label_by_key)
    with _Contained("The metric glossary", st.sidebar):
        render_metric_glossary(labels, custom_columns, key_by_label)
    with _Contained("The TA Rules flowchart", st.sidebar):
        render_ta_rules_flowchart()
    with _Contained("Custom Columns", st.sidebar):
        render_custom_columns_manager()
    with _Contained("Stage Analysis upload", st.sidebar):
        render_stage_analysis_upload()
    with _Contained("Ticker Notes", st.sidebar):
        render_ticker_notes_manager()
    with _Contained("Settings · Models", st.sidebar):
        render_model_settings()
        render_key_count()

    order = st.session_state.get(SHARED_ORDER_KEY)
    if order is None:   # the column panel itself failed before seeding it
        order = [key_by_label[lbl] for lbl in default_visible if lbl in key_by_label]
    return [k for k in order if k not in unused], label_by_key, key_by_label


# The flowchart the TA Rules column follows. The image lives in the PRIVATE
# data repo, not here: this code repo is public, and the chart was shared
# privately by the trader who wrote the rules.
TA_RULES_FLOWCHART_FILE = "ta_rules_flowchart.png"


@st.cache_data(ttl=24 * 3600, max_entries=1, show_spinner=False)
def _load_ta_rules_flowchart(repo, branch, _token):
    """The flowchart PNG's bytes from the data repo. Raises instead of
    returning None on failure, so st.cache_data does not keep a failed fetch
    for a whole day."""
    data = read_remote_bytes(_token, repo, branch, TA_RULES_FLOWCHART_FILE)
    if not data:
        raise FileNotFoundError(TA_RULES_FLOWCHART_FILE)
    return data


def render_ta_rules_flowchart():
    """Sidebar expander showing the TA Rules flowchart image. It is fetched
    only while the expander is open (on_change="rerun" gives it an .open
    state): a plain expander runs its body on every rerun, collapsed or not,
    which would download the image on every page load for no one."""
    exp = st.sidebar.expander("TA Rules flowchart", key="ta_rules_flowchart_exp", on_change="rerun")
    if not exp.open:
        return
    with exp:
        token, repo, branch = get_data_repo_config(st.secrets)
        if not token:
            st.caption("The flowchart is kept in the private data repo, and DATA_REPO_TOKEN is not set.")
            return
        try:
            image = _load_ta_rules_flowchart(repo, branch, token)
        except FileNotFoundError:
            st.caption(f"Could not load {TA_RULES_FLOWCHART_FILE} from the data repo.")
            return
        st.image(image, caption="The TA Rules flowchart — the TA Rules column follows it node for node.")


def render_category_order_manager(label_by_key):
    """Sidebar panel for ranking each categorical column's values.

    These columns can't sort alphabetically in any useful way -- Trend would
    run Downtrend, Strong Downtrend, Strong Uptrend, Uptrend -- so the order
    is yours to set, and it drives apply_sort via load_category_order().

    Deliberately GLOBAL rather than per-tab: "Strong Uptrend outranks
    Uptrend" is a fact about the metric, not about a watchlist. Each tab's
    own direction control still flips the ranking independently.
    """
    saved = load_column_prefs_full().get("category_order") or {}
    current = load_category_order()

    # Metric field -> the label its column is shown under, so the panel reads
    # in the same words as the sort dropdown. Falls back to the field name for
    # a metric with no column of its own.
    label_for = {
        "trend": "Trend", "volume_trend": "Vol Trend", "sentiment": "Sentiment",
        "expert_take": "Expert Take", "expert_action": "Expert Action", "expert_news_backed": "Expert News?", "conviction": "Conviction",
        "flag": "Flag", "tech_uptrend": "Tech Uptrend", "ta_rules": "TA Rules",
        "vstop_weekly_direction": "VStop Dir", "interested": "Interested",
    }

    with st.sidebar.expander("Category sort order", expanded=False):
        st.caption(
            "Drag to rank each column's values (top = sorted first). Applies to "
            "every tab; a tab's own ↑/↓ still reverses it."
        )
        for field, values in current.items():
            st.markdown(f"**{label_for.get(field, field)}**")
            # Same keying rule as the column reorder above: stable across pure
            # reordering (streamlit_sortables pins its internal drag state to
            # the key), but remounted if the SET of values ever changes.
            sortable_key = f"cat_order_{field}_" + "|".join(sorted(values))
            new_values = sort_items(values, direction="vertical", key=sortable_key)
            if new_values and new_values != values:
                saved[field] = new_values
                update_column_prefs("category_order", saved)
                st.rerun()


def render_metric_glossary(labels, custom_columns, column_key_by_label):
    """Sidebar reference for every metric the filter/alert builders offer,
    sitting right under the column picker -- which is where you look when a
    metric name means nothing to you.

    Deliberately keyed off get_all_filterable_metrics rather than the column
    list, because the two differ: a metric can be filterable without being a
    table column (the breakout metrics were exactly that, which is why
    'Breakout Window' was findable in the alert builder but nowhere else).
    Those are marked so it's clear why they're missing from the picker
    above. Metrics with no definition still get listed, by label alone --
    hiding them would disguise the gap."""
    settings = load_settings()
    metrics = get_all_filterable_metrics(settings, custom_columns)
    defs = metric_definitions(settings, labels, custom_columns)

    def _is_a_column(label, key):
        """A metric shows up as a column under EITHER the same label
        ("Tech Uptrend" is the metric tech_uptrend but the column
        tech_uptrend_label) OR the same key (the EMA columns, whose label
        tracks the configured period). last_close is the mandatory "Last"
        column, which build_column_defs deliberately omits. Matching on only
        one of the three mislabels real columns as alert-only."""
        return (label in column_key_by_label
                or key in set(column_key_by_label.values())
                or key == "last_close")

    with st.sidebar.expander("Metric glossary", expanded=False):
        st.caption(
            "Every metric available in the custom filter and alert condition builders. "
            "‘Not a table column’ means it can be filtered/alerted on but isn't offered in "
            "the column picker above."
        )
        query = st.text_input(
            "Search metrics", "", key="metric_glossary_search",
            placeholder="e.g. breakout",
        ).strip().lower()

        shown = 0
        for label in sorted(metrics):
            key = metrics[label]
            text = defs.get(key, "")
            if query and query not in label.lower() and query not in text.lower():
                continue
            shown += 1
            note = "" if _is_a_column(label, key) else " · *not a table column*"
            st.markdown(f"**{label}**{note}")
            st.caption(text or "_No definition written yet._")

        if not shown:
            st.caption(f"No metric matches “{query}”.")


def render_custom_columns_manager():
    """Sidebar 'Custom Columns' expander, right below 'Columns to show /
    reorder' -- add/edit/delete a formula-based computed column (e.g. '52W
    Distance %' = (week52_high - last_close) / week52_high * 100). Once
    saved here, a custom column is picked up automatically everywhere else
    in the app: build_column_defs (so it's selectable in the picker above),
    get_all_filterable_metrics (so it's usable in the custom filter builder
    and alert conditions), and stock_data.fetch_all_markets (so its value
    is actually computed for every row, including for the headless
    alert_check.py/refresh_data.py scripts -- see custom_columns.py)."""
    custom_columns = load_custom_columns()
    if not os.path.exists(CUSTOM_COLUMNS_FILE):
        # Eagerly create the file (empty list) on first render, same reason
        # column_prefs.json does this -- push_all_config's atomic push fails
        # the WHOLE push if any targeted file doesn't exist yet, and
        # custom_columns.json is now in SYNCABLE_FILES.
        save_custom_columns(custom_columns)
    _settings_cc = load_settings()
    metrics_by_label = get_filterable_metrics(_settings_cc)
    # Numeric metrics only -- a text metric (Trend, Flag, Company Name...) can't
    # be used in arithmetic; see custom_columns.formula_variable_names.
    metrics_by_label = {lbl: key for lbl, key in metrics_by_label.items() if key not in TEXT_METRICS}
    metric_labels_sorted = sorted(metrics_by_label.keys())
    valid_names = set(metrics_by_label.values())
    # Every built-in label a custom column name must not reuse (A09).
    _reserved_labels = (set(get_filterable_metrics(_settings_cc))
                        | set(build_column_defs(ema_col_labels(_settings_cc), [])[1].values())
                        | {"Ticker", "Last"})

    def _insert_metric_row(formula_key, widget_suffix):
        """Renders a 'pick a metric -> Insert' row that appends the chosen
        metric's exact key to the formula text at `formula_key` (in
        st.session_state) and reruns -- lets the user build a formula by
        choosing columns from a dropdown instead of hand-typing metric
        keys, which is easy to mistype (e.g. week52low vs week52_low)."""
        ins1, ins2 = st.columns([3, 1])
        choice = ins1.selectbox(
            "Insert a metric", metric_labels_sorted,
            key=f"cc_insert_choice_{widget_suffix}", label_visibility="collapsed",
        )
        if ins2.button("+ Insert", key=f"cc_insert_btn_{widget_suffix}", width="stretch"):
            key_to_insert = metrics_by_label[choice]
            current = st.session_state.get(formula_key, "")
            sep = "" if not current or current.endswith((" ", "(")) else " "
            st.session_state[formula_key] = f"{current}{sep}{key_to_insert}"
            st.rerun()

    with st.sidebar.expander("Custom Columns", expanded=False):
        st.caption(
            "Define a computed column as a formula over existing metrics -- "
            "e.g. `(week52_high - last_close) / week52_high * 100` for '% off 52W high'. "
            "Use the 'Insert a metric' picker below to add exact column names without typing "
            "them by hand. Only + - * / ** and parentheses are allowed, no other functions. "
            "Saved to custom_columns.json and pushed to the data repo automatically."
        )
        with st.expander("All available metric keys", expanded=False):
            ref_lines = "\n".join(f"- `{k}` — {lbl}" for lbl, k in sorted(metrics_by_label.items()))
            st.markdown(ref_lines)

        if custom_columns:
            st.caption(f"{len(custom_columns)} custom column(s):")
            for col in list(custom_columns):
                with st.container(border=True):
                    st.markdown(f"**{col['name']}** {'' if col.get('enabled', True) else '_(disabled)_'}")
                    _clash = custom_column_name_error(col["name"], custom_columns, _reserved_labels,
                                                      exclude_id=col.get("id"))
                    if _clash:
                        st.warning(f"{_clash} Rename it: where a built-in has this exact name, the built-in is shown instead.")
                    st.code(col.get("formula", ""), language=None)
                    cc1, cc2, cc3 = st.columns(3)
                    new_name = cc1.text_input("Name", value=col["name"], key=f"cc_name_{col['id']}")
                    new_format = cc2.selectbox(
                        "Format", list(FORMAT_CHOICES.keys()),
                        index=list(FORMAT_CHOICES.keys()).index(col.get("format", "number")),
                        format_func=lambda k: FORMAT_CHOICES[k], key=f"cc_format_{col['id']}",
                    )
                    new_enabled = cc3.checkbox("Enabled", value=col.get("enabled", True), key=f"cc_enabled_{col['id']}")
                    formula_key = f"cc_formula_{col['id']}"
                    if formula_key not in st.session_state:
                        # Seed once from the saved formula. Deliberately NOT
                        # passing value=... on the text_input below (every
                        # render) -- Streamlit warns/rejects that combo once
                        # _insert_metric_row() has explicitly written to this
                        # session_state key (the "Insert" button), since a
                        # literal value= and a programmatic session_state
                        # write to the same widget key conflict.
                        st.session_state[formula_key] = col.get("formula", "")
                    _insert_metric_row(formula_key, col["id"])
                    new_formula = st.text_input("Formula", key=formula_key)
                    ok, err = validate_formula(new_formula, valid_names)
                    if not ok:
                        st.error(err)
                    name_err = custom_column_name_error(new_name, custom_columns, _reserved_labels,
                                                        exclude_id=col["id"])
                    if name_err:
                        st.error(name_err)
                    bcol1, bcol2 = st.columns(2)
                    if bcol1.button("Save", key=f"cc_save_{col['id']}", disabled=not ok or bool(name_err), width="stretch"):
                        col["name"], col["formula"], col["format"], col["enabled"] = (
                            new_name.strip() or col["name"], new_formula, new_format, new_enabled,
                        )
                        save_custom_columns(custom_columns)
                        st.rerun()
                    if bcol2.button("Delete", key=f"cc_del_{col['id']}", width="stretch"):
                        custom_columns.remove(col)
                        save_custom_columns(custom_columns)
                        st.rerun()

        st.markdown("**Add a new custom column**")
        nc1, nc2 = st.columns(2)
        add_name = nc1.text_input("Name", key="cc_new_name", placeholder="e.g. % off 52W High")
        add_format = nc2.selectbox(
            "Format", list(FORMAT_CHOICES.keys()), format_func=lambda k: FORMAT_CHOICES[k], key="cc_new_format",
        )
        _insert_metric_row("cc_new_formula", "new")
        add_formula = st.text_input(
            "Formula", key="cc_new_formula",
            placeholder="e.g. (week52_high - last_close) / week52_high * 100",
        )
        add_ok, add_err = (False, "") if not add_formula.strip() else validate_formula(add_formula, valid_names)
        if add_formula.strip() and not add_ok:
            st.error(add_err)
        add_name_err = custom_column_name_error(add_name, custom_columns, _reserved_labels) if add_name.strip() else ""
        if add_name_err:
            st.error(add_name_err)
        if st.button("＋ Add custom column", disabled=not (add_name.strip() and add_ok) or bool(add_name_err), width="stretch"):
            custom_columns.append({
                "id": uuid.uuid4().hex[:8],
                "name": add_name.strip(),
                "formula": add_formula,
                "format": add_format,
                "enabled": True,
            })
            save_custom_columns(custom_columns)
            st.rerun()


def render_stage_analysis_upload():
    """Sidebar 'Stage Analysis upload': import the weekly CSV export (see stage_analysis.py) into the Stage, Stage Mom,
    CE, PEAD, Stage Vol, scan, results and target columns. Nothing is written until 'Import' is pressed, and the preview says what
    matched first -- the export carries bare symbols, so a ticker held under another
    exchange suffix would otherwise just stay blank."""
    stored = load_stage_analysis()
    if not os.path.exists(STAGE_ANALYSIS_FILE):
        # Eager-write, like ticker_notes.json: push_all_config fails the WHOLE push
        # when a targeted file is missing, and this one is in SYNCABLE_FILES.
        save_stage_analysis(stored)

    with st.sidebar.expander("Stage Analysis upload", expanded=False):
        notice = st.session_state.pop("stage_upload_notice", None)
        if notice:
            (st.warning if "failed" in notice or "not pushed" in notice else st.success)(notice)
        meta = stored["meta"]
        if stored["tickers"]:
            st.caption(
                f"{len(stored['tickers'])} tickers stored · last upload {meta.get('uploaded_at', 'unknown')[:10]}"
                + (f" ({meta['source']})" if meta.get("source") else "")
            )
        else:
            st.caption("Nothing uploaded yet.")
        st.caption(
            "Upload the weekly CSV export (columns Ticker, Exchange, Stage, MOM, AvgVol, ...). Tickers it lists replace their stored values; the rest are kept. "
            "The indicator reads the latest full closed week, so upload once a week, after it closes. "
            "Saved to stage_analysis.json and pushed to the data repo."
        )
        nonce = st.session_state.get("stage_upload_nonce", 0)
        uploaded = st.file_uploader("Stage Analysis CSV", type=["csv"], key=f"stage_upload_{nonce}",
                                    label_visibility="collapsed")
        if uploaded is None:
            return
        try:
            records, report = parse_stage_csv(uploaded.getvalue())
        except ValueError as e:
            st.error(str(e))
            return
        universe = sorted({t for tickers in load_watchlists().values() for t in tickers})
        matched, unmatched, missing = match_to_universe(records, universe)
        st.write(f"**{len(matched)}** of your {len(universe)} tickers found in the file.")
        # An export from before the analyst-target columns (2026-12-09) would blank them for the tickers it covers, so say
        # how many of the matched ones carry a target.
        if matched:
            _with_target = sum(1 for f in matched.values() if f.get("target_avg") is not None)
            st.caption(f"{_with_target} of them have an analyst target"
                       + ("" if _with_target else " (an export from before the Target columns would blank them)") + ".")
        # The Wrap scans (2026-12-19): how many scan columns the file carries, and how many matched stocks hit one.
        _wrap_names = report.get("wrap_scan_names") or []
        if _wrap_names and matched:
            _hit = sum(1 for f in matched.values() if f.get("wrap_match_count"))
            st.caption(f"{len(_wrap_names)} Wrap scan(s) in the file; {_hit} of the matched tickers matched at least one.")
        # A column the export dropped or wrote empty blanks what is stored, so say so before the import.
        _column_notice = stage_column_notice(report)
        if _column_notice:
            st.warning(_column_notice)
        if report.get("wrap_mismatch"):
            st.warning(f"{report['wrap_mismatch']} row(s): wrap_combined_scans and the tick columns disagree -- both "
                       "were kept (every name from either).")
        if report["bad_stage"]:
            st.warning(f"{report['bad_stage']} row(s) have a Stage that could not be read: imported with no Stage "
                       "(their Expert Take is Pending).")
        # "Unknown" is the indicator saying it has too little history; neither is a Stage Expert Take can use.
        _no_stage = sum(1 for f in matched.values() if f.get("stage") in (None, "Unknown"))
        if _no_stage:
            st.caption(f"{_no_stage} matched ticker(s) have no Stage in the file: their Expert Take stays Pending.")
        # This file has nothing of TheWrap's: importing it clears those columns for every stock (stage_analysis.merge_upload).
        if not report["has_wrap"] and any((e or {}).get(f) is not None for e in stored["tickers"].values()
                                          for f in WRAP_FIELDS if f not in KEPT_FIELDS):
            st.caption("This file has no TheWrap columns: importing clears the Wrap scans, warnings, RS and Stage 2 run "
                       "stored for every stock. Sector, Industry and Board are kept.")
        for column, values in report["bad_values"].items():
            st.warning(f"{column}: unrecognised value(s) {', '.join(values)} -- words are kept as written, "
                       "numbers and dates that would not read were left blank.")
        # A stock listed on both NSE and BSE: the row of the listing you do not hold.
        _skipped_note, _listing_warning = listing_notices(records, universe)
        if _listing_warning:
            st.warning(_listing_warning)
        if _skipped_note:
            st.caption(_skipped_note)
        if unmatched:
            st.caption("In the file but on none of your watchlists: " + ", ".join(unmatched))
        if missing:
            st.caption("On your watchlists but not in the file (kept as they were): " + ", ".join(missing))
        if st.button(f"Import {len(matched)} tickers", key="stage_upload_import", disabled=not matched,
                     type="primary"):
            save_stage_analysis(merge_upload(stored, matched, uploaded.name, wrap_names=report.get("wrap_scan_names"),
                                             clear_wrap=not report["has_wrap"]))
            st.session_state["stage_upload_nonce"] = nonce + 1
            gh_token, gh_repo, gh_branch = get_data_repo_config(st.secrets)
            if gh_token and gh_repo and not os.environ.get("SKIP_GITHUB_PULL"):
                ok, msg = push_all_config(gh_token, gh_repo, gh_branch, filenames=["stage_analysis.json"],
                                          message="Update Stage Analysis")
                if ok:
                    # The research library reads the Stage only when a data refresh publishes it, and the Worker
                    # runs none on a Friday evening or a weekend: start one now (github_sync.STAGE_REFRESH_WORKFLOW).
                    started, why = start_refresh_after_stage_upload(st.secrets)
                    st.session_state["stage_upload_notice"] = (
                        f"Imported {len(matched)} tickers and pushed to GitHub. "
                        + ("Started a data refresh: the research library gets the new Stage and Expert Take in about "
                           "10 minutes." if started else
                           f"The data refresh failed to start ({why}); the research library gets the new Stage at the "
                           "next scheduled refresh."))
                else:
                    st.session_state["stage_upload_notice"] = (
                        f"Imported {len(matched)} tickers, but the push to GitHub failed: {msg}")
            else:
                st.session_state["stage_upload_notice"] = f"Imported {len(matched)} tickers (not pushed: no data-repo token)."
            st.rerun()


def render_ticker_notes_manager():
    """Sidebar 'Ticker Notes' expander -- pick any ticker from either
    market, jot a free-text note and/or pick a flag color, save instantly
    to ticker_notes.json. This IS the editing surface: the main watchlist
    table is a static HTML table (needed for the sticky header/frozen
    ticker column, see sticky_header_html), so real inline cell-editing
    isn't practical there -- the table only ever displays the result (a
    Notes column, plus the flag color prepended to the ticker symbol
    itself, via flag_marker_html)."""
    watchlists = load_watchlists()
    all_tickers = sorted(set(t for tickers in watchlists.values() for t in tickers))
    if not all_tickers:
        return

    notes = load_ticker_notes()
    if not os.path.exists(TICKER_NOTES_FILE):
        # Eager-write, same reason column_prefs.json/custom_columns.json do
        # this -- push_all_config's atomic push fails the WHOLE push if any
        # targeted file doesn't exist yet, and ticker_notes.json is in
        # SYNCABLE_FILES.
        save_ticker_notes(notes)

    with st.sidebar.expander("Ticker Notes", expanded=False):
        st.caption(
            "Jot a note and/or pick a flag color for any ticker -- the note shows up "
            "in the Notes column, and the flag color marks the ticker symbol itself. "
            "Saved to ticker_notes.json and pushed to the data repo automatically, so the "
            "nightly jobs see a flag the same night. The Thesis shows in its own column and is shared with "
            "Claude chat; notes and flags are not. To write many theses at once, use **📝 Edit theses**."
        )
        picked = st.selectbox("Ticker", all_tickers, key="tn_picked_ticker")
        current_note = get_ticker_note(notes, picked)
        current_flag = get_ticker_flag(notes, picked)

        flag_options = ["(none)"] + FLAG_CHOICES
        current_flag_index = flag_options.index(current_flag) if current_flag in flag_options else 0
        new_flag_choice = st.selectbox(
            "Flag", flag_options, index=current_flag_index, key=f"tn_flag_{picked}",
            format_func=lambda f: f"{FLAG_EMOJI[f]} {f}" if f in FLAG_EMOJI else "(none)",
        )
        new_flag = "" if new_flag_choice == "(none)" else new_flag_choice
        
        note_opts_str = load_settings().get("note_dropdown_options", "").strip()
        if note_opts_str:
            options = [o.strip() for o in note_opts_str.split(",") if o.strip()]
            options = [""] + options + ["Custom..."]
            
            if current_note and current_note not in options and current_note != "Custom...":
                idx = options.index("Custom...")
            else:
                idx = options.index(current_note) if current_note in options else 0
                
            selected_note_opt = st.selectbox("Note Dropdown", options, index=idx, key=f"tn_note_sel_{picked}")
            
            if selected_note_opt == "Custom..." or (current_note and current_note not in options and current_note != "Custom..."):
                new_note = st.text_area("Custom Note", value=current_note, key=f"tn_note_{picked}", height=80)
            else:
                new_note = selected_note_opt
        else:
            new_note = st.text_area("Note", value=current_note, key=f"tn_note_{picked}", height=80)

        # Thesis (owner, 2026-12-20): the investment case, blank until written. Shown in the Thesis column and
        # published with the stock's row, so Claude chat can read it (market_api's thesis group).
        new_thesis = st.text_area("Thesis", value=get_ticker_thesis(notes, picked), key=f"tn_thesis_{picked}",
                                  height=120, help="Why you own or watch this stock. Claude chat can read it.")

        # Both buttons drop the three widgets' state before rerunning, so they
        # re-seed from ticker_notes.json. A keyed widget keeps its session_state
        # value over a changed `value=`/`index=`: after Clear the note box and the
        # flag still showed the cleared values, and the next Save wrote them
        # straight back (found 2026-11-22).
        _tn_widget_keys = (f"tn_note_{picked}", f"tn_flag_{picked}", f"tn_note_sel_{picked}", f"tn_thesis_{picked}")
        scol1, scol2 = st.columns(2)
        if scol1.button("Save", key=f"tn_save_{picked}", width="stretch"):
            set_ticker_note(notes, picked, new_note, new_flag, new_thesis)
            save_ticker_notes(notes)
            for _k in _tn_widget_keys:
                st.session_state.pop(_k, None)
            st.rerun()
        # Clear empties the note and the flag only: a long thesis is not lost to one click (empty its box and Save).
        if scol2.button("Clear", key=f"tn_clear_{picked}", width="stretch",
                        help="Clears the note and the flag. The thesis stays: empty its box and press Save to clear it."):
            set_ticker_note(notes, picked, "", "")
            save_ticker_notes(notes)
            for _k in _tn_widget_keys:
                st.session_state.pop(_k, None)
            st.rerun()

        if notes:
            st.caption(f"{len(notes)} ticker(s) with notes, flags or a thesis:")
            for tk in sorted(notes.keys()):
                entry = notes[tk]
                emoji = FLAG_EMOJI.get(entry.get("flag", ""), "")
                note_text = entry.get("note", "") or ("Thesis: " + entry["thesis"] if entry.get("thesis") else "")
                preview = (note_text[:60] + "…") if len(note_text) > 60 else note_text
                line = f"{emoji} **{tk}**" if emoji else f"**{tk}**"
                if preview:
                    line += f" — {preview}"
                st.markdown(line)


def sync_ai_views_to_github(message, filenames=("expert_views.json", "fundamentals.json"),
                            tickers=(), deleted=()):
    """Push the AI result entries this action changed back to GitHub.

    Only the named `tickers` (set from the local file) and `deleted` keys are
    committed, on top of the file as it is on GitHub NOW -- see
    github_sync.push_json_entry_changes. This used to push the whole local file,
    which reverted every verdict a workflow had committed since this container
    last pulled. The merged result is written back locally so the table shows
    both this action's result and the workflow's.

    Covers fundamentals.json as well as expert_views.json: the re-analyze
    buttons refresh Sentiment too, and a local-only fundamentals.json would be
    silently overwritten by the next pull.
    """
    # Every name here is evaluated on entry, whichever file is being synced.
    # save_fundamentals was once missing from the imports, so EVERY call raised
    # NameError -- after the model calls and the local save, so UI re-analyses
    # were never pushed. checks/test_review_091926.py (T0) runs pyflakes now.
    loaders = {"expert_views.json": (load_expert_views, save_expert_views),
               "fundamentals.json": (load_fundamentals, save_fundamentals)}
    token, repo, branch = get_data_repo_config(st.secrets)
    if not (token and repo):
        st.toast("✓ Saved updated AI views!")
        return
    changes = {}
    for fname in filenames:
        local = loaders[fname][0]()
        upd = {t: local[t] for t in tickers if t in local}
        if upd or deleted:
            changes[fname] = {"set": upd, "delete": list(deleted)}
    if not changes:
        st.toast("✓ Nothing changed to sync.")
        return
    # newer_than_field: a ticker this action tried but failed to re-analyze
    # keeps its old local entry, which must not overwrite a newer one a
    # workflow committed meanwhile. Views carry a UTC "YYYY-MM-DD HH:MM" as_of.
    ok, msg, merged = push_json_entry_changes(token, repo, branch, changes, message,
                                              newer_than_field="as_of")
    if ok:
        for fname, data in merged.items():
            loaders[fname][1](data)
        st.toast("✓ Saved & committed updated AI views to GitHub!")
    else:
        st.toast(f"✓ Saved locally! (GitHub sync: {msg})")


def trigger_ai_refresh_workflow(workflow_file, name, label, markets, pending_only=False):
    """Kick off ONE background AI refresh workflow, scoped to `markets`.

    `pending_only` (owner, 2026-11-08) is the "Retry Pending" button: the job
    analyses only the stocks in scope whose stored view is pending or failed,
    worked out by the job itself from the data repo (the workflow's
    `pending_only` switch). It used to run here, in the browser session, and
    Streamlit stops a session's script when its browser closes or a phone puts
    the tab to sleep -- the finished stocks were never pushed.

    `markets` is the list of REAL registry keys behind the tab the button was
    clicked from (a combined tab passes its member list). It's forwarded, as
    1-based positions in markets.json key order, as the workflow's `markets`
    input, which refresh_expert_views.py /
    refresh_fundamentals.py read back as REFRESH_MARKETS to filter their
    per-watchlist loop -- without it, a "Re-analyze All" clicked from one tab
    re-ran every watchlist in the repo.

    An empty `markets` is refused rather than sent: blank means "all
    watchlists" to those scripts, i.e. exactly the behavior being fixed.
    """
    if not markets:
        st.error("No watchlists configured for this view -- nothing to refresh.")
        return
    try:
        from github_sync import trigger_github_workflow, get_github_config
        token, repo, _ = get_github_config(getattr(st, "secrets", None))
        if not token or not repo:
            st.error("GitHub credentials not found.")
            return
        # Positions in markets.json key order ("2,5"), never the keys: GitHub
        # prints the step env holding this input in the public Actions log
        # before log_redact.py sees anything (owner's review, 2026-11-22). The
        # scripts map them back (market_scope.py) and still accept key names.
        import market_scope
        positions = market_scope.encode(markets, list(load_markets_registry()))
        if not positions:
            st.error("This view's watchlists are not in the registry -- nothing to refresh.")
            return
        inputs = {"markets": positions}
        if pending_only:
            inputs["pending_only"] = "true"
        ok, msg = trigger_github_workflow(token, repo, workflow_file, inputs=inputs)
        if ok:
            # "queued", not "running": concurrency group is per-workflow with
            # cancel-in-progress false, so this waits out any nightly run.
            what = "pending stocks" if pending_only else "refresh"
            st.success(f"{label}: {name} {what} queued in background for {', '.join(markets)}. "
                       "You can close the browser; the results show up here a few minutes after the run ends.")
        else:
            st.error(f"{name} refresh failed: {msg}")
    except Exception as e:
        st.error(f"Failed to start refresh: {e}")


def _reanalyze_tickers_in_dashboard(tickers, results, api_key, sync_message,
                                    scope):
    """Refreshes ONE AI column for `tickers` synchronously, right here in the
    dashboard -- no GitHub Actions workflow involved.

    `scope` is "expert" (Expert Take) or "sentiment" (Sentiment). The two
    columns used to be refreshed together in a single pass, which meant a
    ticker pending in only one of them still paid for both; the controls are
    now split into per-column sections, so each button drives exactly one
    column and syncs only the JSON file it touched.

    Shared by each section's "selected" and "Retry Pending" buttons so both
    scopes refresh identically; kept out of the per-ticker re-analyze button
    (it has its own st.spinner-based version, and deliberately still does both
    columns for its one ticker) since that flow doesn't need a progress bar.
    """
    label = "Expert Take" if scope == "expert" else "Sentiment"
    progress_bar = st.progress(0, text=f"Starting selective {label} re-analysis...")
    # ONE client for the whole batch, both scopes. The sentiment branch used to
    # pass None and let analyze_single_ticker_sentiment build its own per
    # ticker, which reset the retired-key set and the 429 cooldown every time --
    # a revoked key then cost a wasted call per ticker instead of one per run,
    # and the cached genai.Client was rebuilt each pass. st.secrets is passed so
    # the rotation log shows real key names: on Streamlit Cloud the keys live in
    # secrets, not os.environ, so without it every key logs as "caller[N]".
    client = llm_util.make_client(api_key, st_secrets=st.secrets)
    updated_views = load_expert_views() if scope == "expert" else None
    # Section 2 of the Expert Take prompt. Evaluated once for the whole market,
    # not per ticker -- see alerts.active_alerts_by_ticker. `results` is the
    # full market row set, which is what rule scoping and rule-to-rule
    # references need; passing only the selected tickers would change which
    # rules resolve as true.
    alerts_by_ticker = active_alerts_for_prompt(results) if scope == "expert" else None
    # Section 4 of the Expert Take prompt (this quarter's checked fundamentals),
    # read once for the batch. Unreadable -> None, which the prompt renders as
    # "not provided" rather than "no news".
    fund_views = None
    if scope == "expert":
        try:
            fund_views = load_fundamentals()
        except Exception as e:
            print(f"[re-analyze] fundamentals.json unreadable, Expert Take runs without it: {e}")

    # Sentiment first (owner, 2026-11-08): a stock with no valid Sentiment gets
    # one before its Expert Take, so the write-up has the quarter's checked facts
    # (prompt section 4). The same rule as the background runs
    # (refresh_expert_views.py, on any run but the scheduled one).
    sentiment_done = []
    for idx, tk in enumerate(tickers):
        row = next((r for r in results if r["ticker"] == tk), None)
        if not row:
            continue
        company_name = row.get("company_name", tk)
        progress_bar.progress(
            (idx + 1) / len(tickers),
            text=f"{label} for {company_name} ({idx+1}/{len(tickers)})...",
        )
        if scope == "expert" and fund_views is not None and not _is_valid_sentiment_view(fund_views.get(tk)):
            progress_bar.progress((idx + 1) / len(tickers),
                                  text=f"Sentiment first for {company_name} ({idx+1}/{len(tickers)})...")
            try:
                new_sentiment = analyze_single_ticker_sentiment(tk, row, api_key, is_retry=True, client=client)
                if new_sentiment is not None:
                    fund_views[tk] = new_sentiment
                    sentiment_done.append(tk)
            except Exception as e:
                print(f"[re-analyze] sentiment first failed for {tk}, Expert Take goes ahead without it: {e}")
        if scope == "expert":
            try:
                view = generate_expert_view(
                    client, row,
                    active_alerts_text=alerts_text_for(alerts_by_ticker, tk),
                    is_retry=True,
                    fundamental_view=(fund_views.get(tk) or {}) if fund_views is not None else None,
                )
                # Same persistence rules as the nightly batch and the per-ticker
                # button (expert_views.apply_regenerated_view): a failure keeps a
                # fresh prior, ages out a stale one, and is written when there is
                # no prior so the table can show "Failed (Retry)".
                if apply_regenerated_view(updated_views, tk, view):
                    save_expert_views(updated_views)
                if not _is_valid_view(view):
                    progress_bar.progress(
                        (idx + 1) / len(tickers),
                        text=f"⚠️ {tk} expert analysis pending/fallback.",
                    )
            except Exception as e:
                print(f"[re-analyze] expert take failed for {tk}: {e}")
                progress_bar.progress(
                    (idx + 1) / len(tickers),
                    text=f"⚠️ {tk} expert analysis error: {e}",
                )
        else:
            # A failure here keeps the prior view (see
            # analyze_single_ticker_sentiment) and must not abort the loop.
            try:
                analyze_single_ticker_sentiment(tk, row, api_key, is_retry=True, client=client)
            except Exception as e:
                print(f"[re-analyze] sentiment failed for {tk}: {e}")
                progress_bar.progress(
                    (idx + 1) / len(tickers),
                    text=f"⚠️ {tk} sentiment error: {e}",
                )
        time.sleep(3)

    # Only the one file this pass could have written -- a narrower commit than
    # the old both-columns default.
    filename = "expert_views.json" if scope == "expert" else "fundamentals.json"
    sync_ai_views_to_github(sync_message, filenames=(filename,), tickers=tickers)
    if sentiment_done:
        sync_ai_views_to_github(f"Sentiment first for {len(sentiment_done)} ticker(s) via UI",
                                filenames=("fundamentals.json",), tickers=sentiment_done)
    st.rerun()


def _model_settings_budget_text(step, budget):
    if model_settings.STEPS[step]["kind"] == "search":
        return "-"
    if budget in (0, None):
        return "off"
    return f"{budget // 1024}k" if isinstance(budget, int) and budget % 1024 == 0 else str(budget)


def _model_settings_flip_rows(step, delta):
    key = f"ms_rows_{step}"
    st.session_state[key] = max(1, min(8, st.session_state.get(key, 1) + delta))


KEY_USAGE_READ_TTL_S = 60


def _render_key_usage():
    """Today's Gemini calls per key and model (llm_util.key_usage_table), read from the shared table through the Vercel
    function: this app holds no database secret, only MARKET_API_URL and MARKET_API_TOKEN (the values the transcription app
    uses). Its own pending counts are sent first, so the table is current to the call."""
    import requests
    url, token = llm_util._usage_endpoint(), os.environ.get("MARKET_API_TOKEN", "").strip()
    if not (url and token):
        st.caption("To show the shared counts, add MARKET_API_URL and MARKET_API_TOKEN to this app's secrets (the same values the "
                   "transcription app uses).")
        return
    # Read at most once a minute (2026-11-29 review): the box stays ticked, so every click anywhere in the app reran a
    # send and a blocking GET to the Vercel function (seconds on a cold start). The button reads now.
    cached = st.session_state.get("_key_usage_read")
    fresh = st.button("↻ Read the counts now", key="ms_key_usage_reload")
    if fresh or not cached or time.monotonic() - cached["at"] > KEY_USAGE_READ_TTL_S:
        llm_util.flush_key_usage()
        try:
            r = requests.get(url, params={"usage": "today"}, headers={"Authorization": f"Bearer {token}"}, timeout=20)
            if r.status_code != 200:
                st.caption(f"Couldn't read the counts: the usage endpoint answered {r.status_code}.")
                return
            body = r.json()
        except Exception as e:
            st.caption(f"Couldn't read the counts ({type(e).__name__}).")
            return
        st.session_state["_key_usage_read"] = {"at": time.monotonic(), "body": body}
    else:
        body = cached["body"]
    table = llm_util.key_usage_table(body.get("rows") or [], [k for _, k in llm_util.gemini_api_keys(st.secrets)])
    if not table:
        st.caption(f"No calls counted for {body.get('day')} yet. The transcription app and the nightly jobs add theirs as they run.")
        return
    st.dataframe(table, hide_index=True, width="stretch")
    st.caption(f"Quota day {body.get('day')} (Pacific: it resets at midnight there, 3 AM Eastern). Every request sent to Google "
               "counts, failures and retries included, as it does against a daily limit. Added every few minutes and when a job "
               "ends, so the latest calls may not show yet.")


def render_key_count():
    """One line under Settings · Models: how many Gemini keys THIS app holds (owner, 2026-11-30, as the transcription app's
    sidebar says). The keys come from the dashboard's own Streamlit secrets (a joined GEMINI_API_KEYS counts each key), so a
    misnamed secret shows here instead of only as failed Re-analyze buttons. The Calls per key table can list 8 keys while
    this app holds none: its rows come from the shared table, which the jobs and the transcription app fill. Never a key."""
    n = len(llm_util.gemini_api_keys(st.secrets))
    if n > 1:
        st.sidebar.caption(f"🔑 {n} Gemini keys in rotation")
    elif n == 1:
        st.sidebar.caption("🔑 1 Gemini key (put more in GEMINI_API_KEYS, comma-separated, to share the load)")
    else:
        st.sidebar.caption("⚠️ No Gemini key in this app's secrets: Re-analyze can't run here. Add GEMINI_API_KEYS "
                           "(the keys, comma-separated) to the app's Streamlit secrets.")


def render_model_settings():
    """Sidebar "Settings · Models" (owner, 2026-10-31): every place the app calls a model -- the news
    digest's search, filter and collation, Expert Take's search and write-up, Sentiment's two searches
    and reasoning, and the market read -- with, per step, an ordered chain of models, how many times
    each is tried (each retry on another key), the thinking budget, a Test button, Save and Default,
    and a model repository to add, test and drop models. Saved into settings.json (pushed
    automatically); the scheduled jobs read it at their next run (model_settings.py).

    Built only while the expander is open (on_change="rerun" gives it an .open state), like the TA
    flowchart: a plain expander runs its body on every rerun, and this one makes a client and a table."""
    exp = st.sidebar.expander("⚙️ Settings · Models", key="model_settings_exp", on_change="rerun")
    if not exp.open:
        return
    with exp:
        settings = load_settings()
        notice = st.session_state.pop("model_settings_notice", None)
        if notice:
            st.success(notice)
        # The skip list comes first (owner, 2026-11-07 as a 3.8 Flash checkbox; 2026-11-15 any models). One widget for
        # one setting, saved on change; the chains below are left as they are, so taking a model off the list puts
        # it back in every chain that has it.
        _skip_now = sorted(model_settings.skipped_models(settings))
        _skip_labels = {m["id"]: m["label"] for m in model_settings.repository(settings)}
        _skip_options = list(dict.fromkeys(list(_skip_labels) + _skip_now))
        _skip_new = st.multiselect(
            "Skip these models", _skip_options, default=_skip_now, key="model_settings_skip_models",
            format_func=lambda m: _skip_labels.get(m, model_settings.short(m)),
            placeholder="None skipped",
            help="Every AI step runs as if these models were not in its chain: no call is made to them and nothing "
                 "waits on them (the next model in the chain is tried first). A chain made only of skipped models "
                 "still runs. Your saved chains are not changed. Applies from each job's next run.")
        if sorted(_skip_new) != _skip_now:
            save_settings({"ai_models": model_settings.with_skipped(settings, _skip_new)})
            st.session_state["model_settings_notice"] = (
                "⚙️ Skipped from the next run of every step that uses them: "
                + ", ".join(_skip_labels.get(m, model_settings.short(m)) for m in _skip_new)
                if _skip_new else "⚙️ No model is skipped: every chain runs as saved.")
            st.rerun()
        st.caption("Every AI step, the models it tries in order and how many times each (a retry goes to "
                   "another key). A change applies from each job's next run: the scheduled workflows read "
                   "settings.json, which the app pushes to the data repo automatically.")
        # A list, not a table: the sidebar is too narrow for four columns (only the first showed).
        lines, group = [], None
        for sid, spec in model_settings.STEPS.items():
            cfg = model_settings.resolve(sid, settings)
            if spec["group"] != group:
                group = spec["group"]
                lines.extend(["", f"**{group}**", ""])       # blank lines, or a heading runs into the bullet above
            name = spec["label"].split(" · ", 1)[-1]
            thinking = "" if spec["kind"] == "search" else f" · thinking {_model_settings_budget_text(sid, cfg['budget'])}"
            mark = " · ✎ custom" if cfg["source"] != "default" else ""
            _gone = model_settings.skipped_in(cfg["chain"], settings)
            skipped = (" · skipped: " + ", ".join(_skip_labels.get(m, model_settings.short(m)) for m in _gone)) if _gone else ""
            lines.append(f"- {name}: `{model_settings.describe(cfg['chain'])}`{thinking}{mark}{skipped}")
        st.markdown("\n".join(lines))

        if st.checkbox("🔑 Calls per key today", key="ms_key_usage",
                       help="Every request sent to Google today (Google's quota day, Pacific time), per key and model, from this app, "
                            "the nightly jobs AND the transcription app: they all add to one table. Keys show as a short "
                            "fingerprint, never the key."):
            _render_key_usage()
        else:
            st.session_state.pop("_key_usage_read", None)     # ticking it again reads afresh

        step = st.selectbox("Change a step", list(model_settings.STEPS), index=None, key="model_settings_step",
                            format_func=lambda k: model_settings.STEPS[k]["label"], placeholder="Pick a step...")
        if step:
            _render_model_step_editor(step, settings)

        st.markdown("---")
        if st.toggle("📦 Model repository", key="model_settings_repo_open"):
            _render_model_repository(settings)


def _render_model_step_editor(step, settings):
    spec = model_settings.STEPS[step]
    cfg = model_settings.resolve(step, settings)
    chain = cfg["chain"]
    default_chain = [{"model": m, "attempts": n} for m, n in spec["chain"]]
    st.caption(f"Default: {model_settings.describe(default_chain)}"
               + (f" · thinking {_model_settings_budget_text(step, spec['budget'])}" if spec["kind"] != "search" else ""))
    st.caption("Calls run one after another: a model's tries, then the next model's. Before each retry the wait "
               "doubles (2, 4, 8, 16, then 30 s).")

    rows_key = f"ms_rows_{step}"
    if rows_key not in st.session_state:
        st.session_state[rows_key] = len(chain)
    n = st.session_state[rows_key]
    options = model_settings.options_for(settings, chain)
    repo = {m["id"]: m for m in model_settings.repository(settings)}
    new_chain = []
    for i in range(n):
        seed = chain[i] if i < len(chain) else chain[-1]
        # Stacked, not side by side: the sidebar is too narrow for a model name and a number in one row.
        model = st.selectbox(
            f"Model {i + 1}", options, index=options.index(seed["model"]) if seed["model"] in options else 0,
            key=f"ms_{step}_model_{i}",
            format_func=lambda mid: model_settings.short(mid))
        attempts = st.number_input(f"Tries for model {i + 1}", min_value=1, max_value=model_settings.MAX_ATTEMPTS,
                                   value=seed["attempts"], step=1, key=f"ms_{step}_attempts_{i}",
                                   help="How many times this model is tried before the next one; each retry goes to a different API key, "
                 "after an exponential wait (2 s, doubling, at most 30 s).")
        timeout = st.number_input(
            f"Timeout for model {i + 1} (seconds)", min_value=model_settings.MIN_TIMEOUT_S, max_value=model_settings.MAX_TIMEOUT_S,
            value=int(seed.get("timeout", model_settings.DEFAULT_TIMEOUT_S)), step=10, key=f"ms_{step}_timeout_{i}",
            help="A call to this model that has not answered by then is given up on and the next try (or model) "
                 f"starts. Default {model_settings.DEFAULT_TIMEOUT_S} s; at most {model_settings.MAX_TIMEOUT_S} s.")
        new_chain.append({"model": model, "attempts": int(attempts), "timeout": int(timeout)})
    b1, b2 = st.columns(2)
    b1.button("➕ Add a model", key=f"ms_add_{step}", width="stretch", disabled=n >= 8,
              on_click=_model_settings_flip_rows, args=(step, 1))
    b2.button("➖ Remove last", key=f"ms_del_{step}", width="stretch", disabled=n <= 1,
              on_click=_model_settings_flip_rows, args=(step, -1))

    budget = None
    if spec["kind"] != "search":
        choices = list(model_settings.COLLATION_BUDGET_CHOICES if spec["kind"] == "collation" else model_settings.BUDGET_CHOICES)
        current = cfg["budget"] if cfg["budget"] is not None else spec["budget"]
        if isinstance(current, str) and not current.isdigit():
            choices.append(current)              # a level kept from the old picker
        elif current not in choices:
            current = min(choices, key=lambda c: abs(c - int(current)))
        budget = st.selectbox("Thinking budget (Gemini models)", choices, index=choices.index(current),
                              key=f"ms_{step}_budget",
                              format_func=lambda b: "Off" if b == 0 else f"{b:,} ({b // 1024}k)" if isinstance(b, int) else str(b))
        if any("gemma" in e["model"] for e in new_chain):
            st.caption("Gemma models take no thinking budget; it applies to the Gemini models in the chain.")
    st.caption(f"Active chain: **{model_settings.describe(new_chain)}**")

    sig = json.dumps([new_chain, budget], sort_keys=True)
    tested = st.session_state.get(f"ms_test_{step}")
    if st.button("🧪 Test", key=f"ms_test_btn_{step}", width="stretch",
                 help="One real call on each model in the chain, shaped like this step's own calls."):
        api_key = get_gemini_api_keys(st.secrets)
        client = llm_util.make_client(api_key, st_secrets=st.secrets) if api_key else None
        if client is None:
            st.warning("No Gemini API key is configured here, so there is nothing to test with.")
        else:
            results = []
            with st.spinner(f"Testing {len(set(e['model'] for e in new_chain))} model(s)..."):
                wait = {}
                for e in new_chain:
                    wait.setdefault(e["model"], e["timeout"])
                for m, secs_allowed in wait.items():
                    results.append((m, *model_settings.test_call(client, step, m, budget, timeout=secs_allowed)))
            st.session_state[f"ms_test_{step}"] = {"sig": sig, "results": results}
            tested = st.session_state[f"ms_test_{step}"]
    if tested and tested["sig"] == sig:
        for m, ok, detail, secs in tested["results"]:
            st.caption(f"{'✅' if ok else '❌'} `{model_settings.short(m)}` · {_escape_markdown_dollars(detail)} · {secs:.1f} s")

    c1, c2 = st.columns(2)
    if c1.button("💾 Save", key=f"ms_save_{step}", width="stretch"):
        save_settings({"ai_models": model_settings.with_step(settings, step, new_chain, budget)})
        st.session_state.pop(f"ms_test_{step}", None)
        st.session_state["model_settings_notice"] = (
            f"⚙️ {spec['label']}: now {model_settings.describe(new_chain)}. Applies from its next run.")
        st.rerun()
    if c2.button("↺ Default", key=f"ms_reset_{step}", width="stretch", disabled=cfg["source"] == "default"):
        save_settings(model_settings.reset_changes(settings, step))
        for k in [k for k in st.session_state if k.startswith((f"ms_{step}_", f"ms_test_{step}", rows_key))]:
            st.session_state.pop(k, None)
        st.session_state["model_settings_notice"] = f"⚙️ {spec['label']}: back to the default."
        st.rerun()


def _render_model_repository(settings):
    """The models the pickers offer: test one, drop one, add one."""
    repo = model_settings.repository(settings)
    st.caption("Models the pickers above offer. Add a new model, test it, or drop one you no longer use.")
    st.dataframe([{"Model ID": m["id"], "Name": m["label"],
                   "Thinking": (f"{m['default_budget'] // 1024}k" if m["supports_thinking"] and m.get("default_budget") else
                                "yes" if m["supports_thinking"] else "no")} for m in repo],
                 hide_index=True, width="stretch")
    ids = [m["id"] for m in repo]
    label_of = {m["id"]: f"{m['label']} ({model_settings.short(m['id'])})" for m in repo}

    def _client():
        api_key = get_gemini_api_keys(st.secrets)
        return llm_util.make_client(api_key, st_secrets=st.secrets) if api_key else None

    t1, t2 = st.columns([3, 1])
    pick = t1.selectbox("Test a model", ids, format_func=label_of.get, key="ms_repo_test_pick")
    if t2.button("Test", key="ms_repo_test_btn", width="stretch"):
        client = _client()
        if client is None:
            st.warning("No Gemini API key is configured here.")
        else:
            info = next(m for m in repo if m["id"] == pick)
            ok, detail, secs = model_settings.test_call(client, "R1", pick, info["default_budget"] if info["supports_thinking"] else 0)
            (st.success if ok else st.error)(f"{'✅' if ok else '❌'} `{model_settings.short(pick)}` · {_escape_markdown_dollars(detail)} · {secs:.1f} s")

    d1, d2 = st.columns([3, 1])
    if len(ids) > 1:
        drop = d1.selectbox("Drop a model", ids, format_func=label_of.get, key="ms_repo_drop_pick")
        if d2.button("Drop", key="ms_repo_drop_btn", width="stretch"):
            save_settings({"ai_model_repository": [m for m in repo if m["id"] != drop]})
            st.session_state["model_settings_notice"] = (f"📦 Dropped `{model_settings.short(drop)}` from the repository "
                                                         "(a chain already using it keeps working).")
            st.rerun()

    new_id = st.text_input("New model ID", placeholder="e.g. gemini-3.9-flash", key="ms_repo_add_id").strip()
    new_label = st.text_input("Display name", placeholder="e.g. Gemini 3.9 Flash", key="ms_repo_add_label").strip()
    new_thinks = st.checkbox("Supports thinking", value=not new_id.startswith("gemma-"), key="ms_repo_add_thinks")
    a1, a2 = st.columns(2)
    if a1.button("🧪 Test it", key="ms_repo_add_test", disabled=not new_id, width="stretch"):
        client = _client()
        if client is None:
            st.warning("No Gemini API key is configured here.")
        else:
            ok, detail, secs = model_settings.test_call(client, "R1", model_settings.full_id(new_id), 4096 if new_thinks else 0)
            (st.success if ok else st.error)(f"{'✅' if ok else '❌'} `{new_id}` · {_escape_markdown_dollars(detail)} · {secs:.1f} s")
    if a2.button("➕ Add", key="ms_repo_add_btn", disabled=not new_id, width="stretch"):
        mid = model_settings.full_id(new_id)
        if mid in ids:
            st.warning(f"`{model_settings.short(mid)}` is already in the repository.")
        else:
            save_settings({"ai_model_repository": repo + [{"id": mid, "label": new_label or model_settings.short(mid),
                                                           "supports_thinking": new_thinks,
                                                           "default_budget": 4096 if new_thinks else None}]})
            for k in ("ms_repo_add_id", "ms_repo_add_label"):
                st.session_state.pop(k, None)
            st.session_state["model_settings_notice"] = f"📦 Added `{model_settings.short(mid)}` to the repository."
            st.rerun()


def render_expert_analysis_control_bar(market, results, combined_markets=None):
    expert_views = _run_load("expert_views", load_expert_views)
    # All configured keys, not just the primary: on Streamlit Cloud the backup
    # lives in st.secrets, which llm_util cannot read on its own, so the UI has
    # to pass them down or these paths would pin every call to one key.
    api_key = get_gemini_api_keys(st.secrets)

    all_tickers = [r["ticker"] for r in results]

    # No clean-up of views for stocks no longer in a watchlist here any more
    # (2026-11-22). It ran on every tab of every render, deleted each
    # expert_views.json key missing from THIS container's watchlist.json and
    # pushed the deletion -- and a container whose watchlist.json was behind (an
    # edit from another device not pulled yet) deleted the view of a stock just
    # added there. refresh_expert_views.py prunes orphans against the data repo's
    # watchlists every night (_prune_orphans), which is the one place it belongs.

    # --- Detect pending tickers per AI column (includes newly added ones with
    # no entry at all) ---
    # Tracked separately, one list per column: the controls below are split
    # into an Expert Take section and a Sentiment section, and each section's
    # "Retry Pending" must only re-run the column it owns. A ticker whose
    # Expert Take is fine but whose Sentiment is pending shows up in exactly
    # one of these -- previously a single merged list forced both columns to
    # be regenerated for it.
    fundamentals_now = _run_load("fundamentals", load_fundamentals)
    # A stock with no Stage Analysis is left out of Expert Take's count (owner,
    # 2026-11-08): its verdict is Pending until a Stage upload covers it, the
    # nightly and retry jobs skip it ("no Stage Analysis yet"), and a retry could
    # never clear it -- so it kept the button red.
    expert_pending = [r["ticker"] for r in results
                      if r.get("stage") in STAGES and not _is_valid_view(expert_views.get(r["ticker"]))]
    sentiment_pending = [
        tk for tk in all_tickers if not _is_valid_sentiment_view(fundamentals_now.get(tk))
    ]

    # The REAL registry keys behind this tab, for scoping the background
    # workflow. A combined tab spans its configured member watchlists; a real
    # tab is just itself. Empty only for a combined tab with zero members --
    # see the disabled "Re-analyze All" below, since an empty `markets` input
    # would mean "every watchlist" to the refresh scripts.
    scope_markets = list(combined_markets) if combined_markets is not None else [market]

    # Folded by default: these are set-once controls, and leaving them open
    # pushed the watchlist table below the fold on every visit. The loads and
    # the stale-ticker cleanup above stay outside -- they are side effects that
    # must run whether or not the panel is open.
    from stock_data import load_settings
    settings_now = load_settings()

    def _render_ai_section(scope, heading, pending, model_key, budget_key,
                           workflow_file, workflow_name):
        """One column's controls: model + thinking budget, a ticker picker, and
        the three run buttons. Both sections are built from this so Expert Take
        and Sentiment can never drift apart in layout or behavior -- only in
        which settings keys, pending list and workflow they drive.

        Widget keys are namespaced by BOTH scope and market: two sections on
        every one of several tabs, all live in the same session_state.
        """
        st.markdown(f"##### {heading}")
        # The models, their tries and thinking budget are edited in the sidebar's Settings · Models
        # (model_settings.py), not by a picker drawn on every tab.
        st.caption("Models: sidebar → ⚙️ Settings · Models.")

        c1, c2, c3, c4 = st.columns([3.5, 1.3, 1.8, 1.4])

        selected_to_reanalyze = c1.multiselect(
            "Select tickers to re-analyze",
            options=all_tickers,
            key=f"ev_multisel_{scope}_{market}",
            placeholder=f"Search tickers to re-analyze ({heading})...",
            label_visibility="collapsed",
        )

        if c2.button(
            f"⚡ Re-analyze ({len(selected_to_reanalyze)})",
            key=f"btn_re_sel_{scope}_{market}",
            disabled=not selected_to_reanalyze or not api_key,
            width="stretch",
        ):
            _reanalyze_tickers_in_dashboard(
                selected_to_reanalyze, results, api_key,
                f"Re-analyze selected {scope} ({len(selected_to_reanalyze)} tickers) via UI",
                scope=scope,
            )

        pending_count = len(pending)
        if c3.button(
            f"⚠️ Retry Pending ({pending_count})",
            key=f"btn_re_failed_{scope}_{market}",
            disabled=pending_count == 0 or not scope_markets,
            type="primary" if pending_count > 0 else "secondary",
            help=(f"Runs {workflow_file} in the background for the pending stocks of "
                  f"{', '.join(scope_markets)}: you can close the browser."
                  + (" A stock with no Sentiment gets it first." if scope == "expert" else "")),
            width="stretch",
        ):
            trigger_ai_refresh_workflow(
                workflow_file, workflow_name,
                f"Retry Pending ({pending_count})", scope_markets, pending_only=True,
            )

        if c4.button(
            f"🔄 Re-analyze All ({len(all_tickers)})",
            key=f"btn_re_all_{scope}_{market}",
            disabled=not scope_markets,
            help=(
                f"Runs {workflow_file} in the background for this view's watchlist(s) only: "
                f"{', '.join(scope_markets)}." if scope_markets
                else "No watchlists are configured for this view."
            ),
            width="stretch",
        ):
            trigger_ai_refresh_workflow(
                workflow_file, workflow_name,
                f"Re-analyze All ({len(all_tickers)})", scope_markets,
            )

    with st.expander("🤖 AI Analysis Controls", expanded=False):
        _render_ai_section(
            "expert", "🤖 Expert Take", expert_pending,
            "expert_reasoning_model", "expert_thinking_budget",
            "expert-views.yml", "Expert Views",
        )
        st.markdown("---")
        _render_ai_section(
            "sentiment", "🧠 Sentiment", sentiment_pending,
            "sentiment_reasoning_model", "sentiment_thinking_budget",
            "fundamentals.yml", "Sentiment",
        )


def render_expert_view_expander(market, filtered_rows, settings, results=None):
    expert_views = _run_load("expert_views", load_expert_views)
    tickers = [r["ticker"] for r in filtered_rows]
    if not tickers:
        return

    v_colors = {"ACCUMULATE": "#1a7a3a", "HOLD": "#7a6a00", "CAUTION": "#7a1a1a"}
    v_badges = {"ACCUMULATE": "🟢 ACCUMULATE / ADD", "HOLD": "🟡 HOLD / WATCH", "CAUTION": "🔴 CAUTION / EXIT"}
    # All configured keys, not just the primary: on Streamlit Cloud the backup
    # lives in st.secrets, which llm_util cannot read on its own, so the UI has
    # to pass them down or these paths would pin every call to one key.
    api_key = get_gemini_api_keys(st.secrets)
    # Was missing entirely, so the per-ticker re-analyze button below raised
    # NameError the moment it was clicked.

    ev_label = f"🤖 AI Stock Expert Views ({market} — {len(tickers)} tickers)"
    # Build the cards only while the expander is open. A plain expander runs its
    # body collapsed or not, so every tab sent a card and a Re-analyze button per
    # ticker on every rerun -- the bulk of a phone's first load (Brave Android
    # lagged, 2026-10-19), and on desktop ~380 KB and 480 buttons per click with
    # 7 lists of 40 stocks (2026-11-22, when desktop took this path too).
    # Opening it costs one rerun. The Expert Take column does not come from here.
    ev_exp = st.expander(ev_label, key=f"ev_exp_{market}", on_change="rerun")
    if not ev_exp.open:
        return

    with ev_exp:
        # Scrollable container for all ticker cards
        scroll_html_open = (
            "<div style='max-height:680px; overflow-y:auto; padding-right:6px; "
            "border:1px solid rgba(128,128,128,0.2); border-radius:8px; padding:12px;'>"
        )
        st.markdown(scroll_html_open, unsafe_allow_html=True)

        def _reanalyze_button(ticker, row):
            """Per-ticker re-analyze. Refreshes Expert Take AND Sentiment so one
            click doesn't leave the two AI columns describing different runs."""
            if not api_key:
                return
            if not st.button(f"⚡ Re-analyze {ticker}", key=f"re_ev_{market}_{ticker}",
                             width="content"):
                return
            with st.spinner(f"Re-analyzing {ticker} (Expert Take + Sentiment)..."):
                # One client for both halves of this click: the two calls used to
                # build one each, so a key retired by the first was rediscovered
                # and retried by the second. st_secrets keeps real key names in
                # the rotation log -- see _reanalyze_tickers_in_dashboard.
                single_client = llm_util.make_client(api_key, st_secrets=st.secrets)
                # Sentiment FIRST: Expert Take's prompt now reads this quarter's
                # fundamentals from fundamentals.json (section 4), so running it
                # second hands it the facts this click just refreshed -- the
                # same order as the nightly jobs (Sentiment Tue + Fri, Expert Take Wed + Sat, both 9 PM).
                sent_ok = True
                try:
                    analyze_single_ticker_sentiment(ticker, row, api_key, is_retry=True,
                                                    client=single_client)
                except Exception as e:
                    sent_ok = False
                    st.error(f"Sentiment refresh failed: {e}")
                try:
                    alerts_by_ticker = active_alerts_for_prompt(results or filtered_rows)
                    analyze_single_ticker(
                        ticker, row, api_key,
                        active_alerts_text=alerts_text_for(alerts_by_ticker, ticker),
                        is_retry=True, client=single_client,
                    )
                except Exception as e:
                    if sent_ok:
                        st.warning(f"Sentiment updated; Expert Take refresh failed: {e}")
                    else:
                        st.error(f"Expert Take refresh failed: {e}")
                sync_ai_views_to_github(f"Re-analyze single ticker ({ticker}) via UI", tickers=[ticker])
                st.rerun()

        for ticker in tickers:
            view = expert_views.get(ticker)
            row = next(r for r in filtered_rows if r["ticker"] == ticker)

            if not view or not _is_valid_view(view):
                # Compact pending card. It gets a re-analyze button too -- these
                # are precisely the tickers worth re-running, and the early
                # `continue` used to deny them one.
                st.markdown(
                    f"<div style='padding:10px 14px; margin-bottom:8px; border-radius:8px; "
                    f"border:1px solid rgba(128,128,128,0.25); background:rgba(128,128,128,0.05);'>"
                    f"<b>{html.escape(ticker)}</b> &nbsp;⚪ Pending — no AI analysis yet.</div>",
                    unsafe_allow_html=True,
                )
                _reanalyze_button(ticker, row)
                continue

            verdict = view.get("verdict", "")
            badge = v_badges.get(verdict, "⚪ PENDING")
            color = v_colors.get(verdict, "#555")
            news_source = view.get("news_source", "")
            as_of = view.get("as_of", "")

            # Every model- or search-derived field is escaped: this is LLM output
            # grounded on web search, interpolated into raw HTML, and a literal
            # "<" (e.g. "P/E < 20") or stray markup used to break or swallow the
            # rest of the card.
            _e = lambda k, d="": html.escape(str(view.get(k, d)))
            card_html = (
                f"<div style='padding:14px 16px; margin-bottom:10px; border-radius:10px; "
                f"border-left:4px solid {color}; border:1px solid rgba(128,128,128,0.2); "
                f"background:rgba(0,0,0,0.03);'>"
                f"<div style='font-size:1.05em; font-weight:700; margin-bottom:4px;'>"
                f"{html.escape(ticker)} &nbsp; <span style='color:{color}'>{badge}</span></div>"
                f"<div style='font-size:0.9em; margin-bottom:6px; opacity:0.85;'>"
                f"<b>Headline:</b> {_e('headline')}</div>"
                f"<div style='font-size:0.85em; margin-bottom:4px;'>"
                f"<b>📊 Technical:</b> {_e('technical_summary')}</div>"
                f"<div style='font-size:0.85em; margin-bottom:4px;'>"
                f"<b>📰 Catalyst:</b> {_e('catalyst_summary')}</div>"
                f"<div style='font-size:0.85em; background:rgba(0,100,255,0.06); "
                f"border-radius:6px; padding:6px 10px; margin-bottom:6px;'>"
                f"<b>💡 Action:</b> {_e('actionable_take')}</div>"
                f"<div style='font-size:0.75em; opacity:0.55;'>"
                f"Generated: {html.escape(str(as_of))} · News: {html.escape(str(news_source))} · Model: {_e('model_used', 'gemini-3.5-flash-lite')}</div>"
                f"</div>"
            )
            st.markdown(card_html, unsafe_allow_html=True)

            # Per-ticker re-analyze button
            _reanalyze_button(ticker, row)

        st.markdown("</div>", unsafe_allow_html=True)


def render_market_tab(market, results, settings, visible_keys, label_by_key, sort_levels=None,
                       combined_markets=None, combined_label=None, short_history=None,
                       hidden=False):
    """Renders one watchlist table tab. `market` is either a real registry
    key (single-market tab) or a synthetic key like "all_invested" used only
    for widget-key namespacing / CSV filenames when `combined_markets` is
    set (a combined tab spanning several real markets' concatenated
    `results`) -- see the module-level combined-tab wiring below for how
    the two are told apart. A combined tab has no single benchmark, no
    watchlist editor (ticker membership is edited from the real per-market
    tabs, unaffected by this), and a friendlier empty-state message.

    `hidden`: this tab is not the one on screen. The table, the AI-review box
    and the Expert Views cards are then not built: they were ~90% of what a
    phone downloaded on first load (2026-10-19), for tabs it could not see, and
    since 2026-11-22 desktop skips them too -- it re-sent ~5.5 MB of HTML per
    click with 7 lists of 40 stocks, 5.1 MB of it the eight hidden tables. The
    filter, search and editor widgets above still run, so their state survives
    switching away; switching tabs already reruns (st.tabs on_change="rerun"),
    which builds the newly shown tab."""
    benchmarks = get_benchmarks(settings)
    labels = ema_col_labels(settings)
    custom_columns = load_custom_columns()
    filterable_metrics = get_all_filterable_metrics(settings, custom_columns)

    # The benchmark(s) these rows were ACTUALLY measured against, for the caption
    # below and the RS-formula footer. fetch_all_markets uses each ticker's own
    # index (ticker_index.json -- SPY or ^CRSLDX) and falls back to the
    # watchlist's markets.json benchmark only for a ticker it could not
    # classify. This used to print the watchlist's benchmark, so a watchlist
    # registered with ^IXIC said "Mansfield RS vs ^IXIC" over rows that were
    # all measured against SPY.
    bench = " / ".join(sorted({
        INDEX_DEFINITIONS.get(r.get("index_name")) or benchmarks.get(r.get("market"), "SPY")
        for r in results
    })) or "each ticker's index"
    rs_caption = f"Mansfield RS vs {bench} (each ticker's own index -- see the Index column)"
    st.caption(
        f"{labels['w_fast']}/{labels['w_mid']}/{labels['w_slow']} · "
        f"{labels['d_fast']}/{labels['d_mid']}/{labels['d_slow']} · "
        f"RSI({settings['rsi_period']}) D/W/M · {rs_caption} "
        f"(D lookback={settings['rs_lookback_daily']}, W lookback={settings['rs_lookback_weekly']}, "
        f"M lookback={settings['rs_lookback_monthly']})"
    )

    if results:
        starts = [r["data_start"] for r in results if r.get("data_start")]
        ends = [r["data_end"] for r in results if r.get("data_end")]
        stale = [r["ticker"] for r in results if r.get("sessions_behind", 0) >= STALE_MISSED_SESSIONS]
        if starts and ends:
            range_msg = f"Price history used: **{min(starts)} → {max(ends)}**"
            if len(set(ends)) > 1:
                range_msg += f" (latest close date varies by ticker, oldest is {min(ends)})"
            st.caption(range_msg)
            if stale:
                st.caption(
                    f"⚠️ {len(stale)} ticker(s) are {STALE_MISSED_SESSIONS}+ sessions behind (likely a data-provider lag, "
                    f"common for NSE/.NS tickers): {', '.join(stale[:8])}"
                    + (f" +{len(stale) - 8} more" if len(stale) > 8 else "")
                    + ". See the 'Data Thru' column below for the exact date per ticker."
                )

    # combined_markets is a LIST for a combined tab (possibly empty, if every
    # member was unchecked) and None for a real tab -- checked by identity,
    # not truthiness, so an empty-but-configured combined tab doesn't fall
    # through to the real-tab branch below (which would try to edit a
    # watchlist named "all_invested"/"all_watchlist" and break).
    is_combined = combined_markets is not None
    if is_combined:
        market_display_label = combined_label or market
        registry_all = load_markets_registry()
        # Every REAL market is a candidate member, regardless of whether it's
        # currently in this group -- membership across the two combined tabs
        # is independent (a watchlist can feed both, one, or neither).
        member_label_to_key = {info["label"]: k for k, info in registry_all.items()}
        member_key_to_label = {k: lbl for lbl, k in member_label_to_key.items()}
        current_labels = [member_key_to_label[k] for k in combined_markets if k in member_key_to_label]
        _show_flash(market)
        with st.expander(f"⚙️ Configure {market_display_label}", expanded=False):
            st.caption(
                "This view is a read-only, derived merge of the watchlists selected below -- "
                "ticker lists are edited from each watchlist's own tab, not here."
            )
            selected_labels = st.multiselect(
                "Watchlists feeding this view", options=list(member_label_to_key.keys()),
                default=current_labels, key=f"group_members_{market}",
            )
            if st.button("Save", key=f"save_group_{market}"):
                new_members = [member_label_to_key[lbl] for lbl in selected_labels]
                groups = load_watchlist_groups()
                groups[market] = new_members
                save_watchlist_groups(groups)
                gh_token, gh_repo, gh_branch = get_data_repo_config(getattr(st, "secrets", None))
                if gh_token and gh_repo:
                    ok, msg = push_all_config(
                        gh_token, gh_repo, gh_branch, filenames=["watchlist_groups.json"],
                        message=f"Update {market_display_label} membership",
                    )
                    if not ok:
                        _queue_flash(market, "error", f"Failed to push to GitHub: {msg}")
                st.rerun()
    else:
        watchlists = load_watchlists()
        market_display_label = load_markets_registry().get(market, {}).get("label", market)
        _wl_empty = not watchlists.get(market)
        _show_flash(market)
        with st.expander(f"Edit {market_display_label}", expanded=_wl_empty):
            render_watchlist_editor(market, watchlists)

    if not results:
        empty_msg = f"No {market_display_label} tickers with enough data yet."
        if not is_combined:
            empty_msg += " Add tickers above."
        elif not combined_markets:
            empty_msg += " No watchlists are feeding this view yet -- configure it above."
        else:
            empty_msg += " Add tickers from the individual tabs above."
        st.info(empty_msg)
        return

    # Filters (owner, 2026-12-04): nothing is listed up front. Pick ONE column and the panel shows the control
    # that fits it -- any of several values for a column with a fixed value set, an operator and a number for a
    # number column, Above / Below for a moving average, S1..S4 for the current Stage -- then Add. What is added
    # is one row each (join | text | remove); every row after the first can be joined to the one above with AND
    # (the default) or OR, and a run of ORs is a group: Stage is S2 AND (RSI-D > 60 OR RS-W > 10). They live in
    # session_state per tab (not saved; "Save as scan" keeps them as an alert rule set to Scan only).
    # The expander's TITLE IS CONSTANT: it used to read "Filters (2 active)", and Streamlit treats an expander
    # whose label changes as a new element, so adding or removing a criterion collapsed the box. The count and
    # the summary sit in a caption just BELOW it, so a forgotten filter still shows when the box is closed
    # (a caption above would move the expander's position and have the same effect).
    # Rows are keyed by the spec's id, never its place in the list: removing a row must not hand its widgets'
    # state to the row below. quick_filters.py holds the maths (it goes through filters.passes_filter_chain's
    # engine, as custom filters and alerts do).
    qf_key = f"qf_specs_{market}"
    qf_specs = quick_filters.clean_specs(st.session_state.get(qf_key))
    # Each Wrap scan the stored upload knows is its own Yes / No entry (2026-12-19), right after Wrap Match Count.
    # A column no stock has a value for (the other export's) is not offered: a filter on it would match nothing.
    qf_stage = globals().get("stage_analysis_now") or {}
    qf_unused = unused_stage_columns(qf_stage)
    qf_choices = quick_filters.column_choices({lbl: k for lbl, k in filterable_metrics.items() if k not in qf_unused},
                                              wrap_scan_names(qf_stage))
    qf_by_label = {lbl: (kind, key) for lbl, kind, key in qf_choices}

    with st.expander("Filters", expanded=False):
        for qi, qspec in enumerate(qf_specs):
            qr_join, qr_txt, qr_rm = st.columns([1.7, 8, 0.8], vertical_alignment="center")
            if qi == 0:
                qr_join.caption("Where")
            else:
                qjoin = qr_join.segmented_control(
                    "Join with the filter above", ["AND", "OR"], default=qspec.get("join", "AND"),
                    key=f"qf_join_{market}_{qspec['id']}", label_visibility="collapsed",
                    help="AND (default) narrows the list; OR keeps a stock that passes either this one or the one above.",
                )
                qspec["join"] = qjoin or "AND"
            qr_txt.markdown(quick_filters.describe(qspec))
            qr_rm.button("🗑", key=f"qf_rm_{market}_{qspec['id']}", help="Remove this filter",
                         on_click=_qf_remove_click, args=(market, qspec["id"]))
        st.session_state[qf_key] = qf_specs

        # One line: column | operator (or Above / Below, or "is any of") | value | Add. Labels are collapsed;
        # the placeholders say what each cell is. Add is a CALLBACK (_qf_add_click), not a branch of the script:
        # resetting the picker to "Choose a column..." has to happen before the picker is drawn again, and
        # popping its key after it was drawn (the old way) left the browser showing the old pick.
        qf_col_key = f"qf_col_{market}"
        qa_col, qa_op, qa_val, qa_add = st.columns([3, 1.5, 3.5, 1], vertical_alignment="center")
        qf_pick = qa_col.selectbox(
            "Add a filter", [QF_PLACEHOLDER] + [c[0] for c in qf_choices], key=qf_col_key,
            label_visibility="collapsed",
            help="Pick a column, then set its value. Filters combine with AND; switch a row to OR to group it with the one above.",
        )
        if qf_pick != QF_PLACEHOLDER and qf_pick in qf_by_label:
            qf_kind, qf_metric = qf_by_label[qf_pick]
            qf_args = (market, qf_kind, qf_metric, qf_pick)
            if qf_kind in ("cat", "stage"):
                qa_op.markdown("is any of")
                qa_val.multiselect(
                    "Value(s)", quick_filters.options_for(qf_kind, qf_metric), key=f"qf_val_{market}_{qf_pick}",
                    label_visibility="collapsed", placeholder="Pick value(s)",
                    help="Matches if it is ANY of the picked values.",
                )
            elif qf_kind == "wrap":
                qa_op.markdown("matched?")
                qa_val.selectbox("Matched", quick_filters.WRAP_ANSWERS, key=f"qf_wrap_{market}_{qf_pick}",
                                 label_visibility="collapsed",
                                 help="Yes: the stock matched this scan in the latest upload. No: it was checked and did not.")
            elif qf_kind == "ema":
                qa_op.selectbox("Close is", quick_filters.EMA_SIDES, key=f"qf_side_{market}_{qf_pick}",
                                label_visibility="collapsed")
                qa_val.markdown("the average")
            else:
                qa_op.selectbox("Operator", quick_filters.NUM_OPERATORS, key=f"qf_op_{market}_{qf_pick}",
                                label_visibility="collapsed")
                qa_val.text_input(
                    "Number", key=f"qf_num_{market}_{qf_pick}", label_visibility="collapsed", placeholder="e.g. 45, 5%, 10L",
                    help="e.g. 45, -5, 1,000,000, 5%, 10L, 2Cr.",
                )
            qa_add.button("＋ Add", key=f"qf_add_{market}", on_click=_qf_add_click, args=qf_args)
            _qf_err = st.session_state.get(f"qf_err_{market}")
            if _qf_err and _qf_err[0] == qf_pick:
                st.warning(_qf_err[1])
        else:
            st.session_state.pop(f"qf_err_{market}", None)
        if qf_specs:
            qs_name, qs_btn = st.columns([4, 1.6], vertical_alignment="center")
            qs_name.text_input("Scan name", key=f"qf_scanname_{market}", label_visibility="collapsed",
                               placeholder="Name this scan to keep these filters")
            qs_btn.button("💾 Save as scan", key=f"qf_savescan_{market}", on_click=_qf_save_scan_click,
                          args=(market, "ALL" if is_combined else market),
                          help="Keeps these filters as a scan (an alert rule that never sends): pick it under "
                               "Filter by Saved Scans / Alerts on any tab.")
            _scan_msg = st.session_state.pop(f"qf_scanmsg_{market}", None)
            if _scan_msg:
                getattr(st, _scan_msg[0])(_scan_msg[1])
        if qf_specs:
            st.button("Clear all filters", key=f"qf_clear_{market}", on_click=_qf_clear_click, args=(market,))
    # An st.empty() slot, so the line occupies a place whether or not it has text: a caption that came and went
    # moved the Advanced filters expander below it, and an unkeyed expander whose place changes is rebuilt.
    qf_summary = st.empty()
    if qf_specs:
        qf_summary.caption(f"{len(qf_specs)} filter{'s' if len(qf_specs) != 1 else ''} active: "
                   f"{quick_filters.describe_all(qf_specs)}")

    search = st.text_input("Ticker search", "", key=f"search_{market}").strip().upper()

    with st.expander("Advanced filters (saved: metric vs metric, AND/OR chains)", expanded=False):
        active_custom_filters = render_custom_filter_builder(
            market, filterable_metrics, definitions=metric_definitions(settings, labels, custom_columns)
        )

    # Filter this watchlist by any saved rule from the Alert Rules tab --
    # reuses the exact same condition-chain engine (filters.passes_filter_chain)
    # that alerts and custom filters use, so results match what that rule
    # would flag. Rules are listed regardless of the market tab they were
    # created for or their scope (US/INDIA/ALL) -- a rule is just a reusable
    # bundle of conditions here, applicable from any tab.
    market_rules_all = load_rules()
    scan_rules_all = [r for r in market_rules_all if r.get("enabled", True) and r.get("conditions")]
    scan_rule_labels = [f"{r.get('name') or '(unnamed)'} [{r['id']}]" for r in scan_rules_all]
    scan_rule_by_label = dict(zip(scan_rule_labels, scan_rules_all))
    # Mode chosen first, then the alerts: selected rules combine per this mode.
    scan_mode = st.segmented_control(
        "Match mode",
        options=["OR", "AND"],
        default="OR",
        key=f"f_scan_mode_{market}",
        help="OR: keep tickers matching any selected alert. AND: keep tickers matching every selected alert.",
    )
    # Single-select controls return None once the chosen option is clicked
    # again; the `== "OR"` test below then silently meant AND.
    scan_mode = scan_mode or "OR"
    selected_scan_labels = st.multiselect(
        "Filter by Saved Scans / Alerts",
        options=scan_rule_labels,
        key=f"f_scans_{market}",
        help="Applies the metric conditions from selected alert/scan rules to this watchlist, "
             f"regardless of which tab or scope the rule was originally set up under. "
             f"Selected rules combine with {scan_mode} logic.",
    )
    selected_scans = [scan_rule_by_label[lbl] for lbl in selected_scan_labels]

    # Resolve rule->rule references once for this market so the scan filter
    # and custom-filter chains work even when a selected rule references
    # another alert (passes_filter_chain needs the shared rule_truth map).
    market_rule_truth, _ = compute_rule_truth(market_rules_all, results)

    filtered = []
    for row in results:
        if search and search not in row.get("ticker", ""):
            continue
        if not quick_filters.passes_all(row, qf_specs):
            continue
        # Selected alert rules combine per scan_mode: OR (any match) or AND (all match).
        if selected_scans:
            rule_passes = [passes_filter_chain(row, sr.get("conditions", []), market_rule_truth) for sr in selected_scans]
            if scan_mode == "OR":
                if not any(rule_passes):
                    continue
            else:
                if not all(rule_passes):
                    continue
        filtered.append(row)

    filtered = apply_filters(filtered, active_custom_filters, market_rule_truth)
    # Each tab carries its own sort now (see saved_sort_levels), so the
    # All Watchlist-only Index-then-%Chg default that used to be hardcoded
    # here is gone -- DEFAULT_SORT covers every tab, this one included.
    filtered = apply_sort_levels(filtered, sort_levels or [])

    render_expert_analysis_control_bar(market, results, combined_markets=combined_markets)
    st.write(f"**Showing {len(filtered)} of {len(results)} tickers**")
    # Watchlist tickers with no row because they are too new to compute (see
    # stock_data.merge_short_history). Without this they just silently weren't
    # in the table, and "of N tickers" didn't count them either.
    _too_new = []
    if short_history:   # usually empty -- skip the watchlist read entirely
        _wl = load_watchlists()
        _tab_tickers = {t for m in (combined_markets if combined_markets is not None else [market])
                        for t in _wl.get(m, [])}
        _too_new = sorted(t for t in short_history if t in _tab_tickers)
    if _too_new:
        st.caption(
            "Not shown — too little price history yet (needs "
            f"{MIN_DAILY_BARS} trading days): "
            + ", ".join(f"{t} ({short_history[t]['bars']})" for t in _too_new)
        )

    if filtered and hidden:
        # A widget not rendered on a run loses its session_state; re-assigning
        # keeps the AI-review selection for when this tab is shown again.
        _k = f"ai_review_tickers_{market}"
        if _k in st.session_state:
            st.session_state[_k] = st.session_state[_k]
    elif filtered:
        def vstop_change_str(row):
            weeks = row.get("vstop_weekly_weeks_since_change")
            if weeks is None:
                return "—"
            # No flip date = the stop never flipped inside the fetched history,
            # so the count is a lower bound (see stock_data's weekly VStop block).
            if row.get("vstop_weekly_last_change") is None:
                return f"{weeks}+"
            return str(weeks)

        raw_df = pd.DataFrame(filtered)
        raw_df["vstop_change"] = [vstop_change_str(r) for r in filtered]
        # Trend / Vol Trend / Tech Uptrend cells carry a hover tooltip
        # (native <span title=...>, see with_tooltip's docstring for why)
        # spelling out which of the underlying conditions passed/failed --
        # so you can see at a glance which one criterion is blocking a
        # better (or worse) read, instead of just the final label.
        raw_df["trend"] = [
            with_tooltip(r["trend"] if r["trend"] else "—", trend_tooltip(r, labels))
            for r in filtered
        ]
        raw_df["ta_rules"] = [
            with_tooltip(r.get("ta_rules") or "—", ta_rules_tooltip(r), nowrap=True) for r in filtered
        ]
        raw_df["volume_trend"] = [
            with_tooltip(r["volume_trend"] if r["volume_trend"] else "—", vol_trend_tooltip(r, settings))
            for r in filtered
        ]
        raw_df["tech_uptrend_label"] = [
            with_tooltip("Yes" if r["tech_uptrend"] else "No", tech_uptrend_tooltip(r, settings, labels))
            for r in filtered
        ]
        raw_df["interested_label"] = ["Yes" if r.get("interested") else "No" for r in filtered]
        # Note text: short preview in the cell, full text on hover/tap (same
        # with_tooltip pattern as Trend/Vol Trend above) so a long note
        # doesn't blow out the column width.
        raw_df["note"] = [
            with_tooltip(_note_preview(r["note"]), r["note"] if len(r["note"]) > 40 else "")
            for r in filtered
        ]
        # Thesis (owner, 2026-12-20): the same preview-and-hover cell as the note; blank until written.
        raw_df["thesis"] = [
            with_tooltip(_note_preview(r.get("thesis") or ""),
                         (r.get("thesis") or "") if len(r.get("thesis") or "") > 40 else "")
            for r in filtered
        ]
        raw_df["flag"] = [
            with_tooltip(
                f"{FLAG_EMOJI[r['flag']]} {r['flag']}" if r["flag"] in FLAG_EMOJI else "—",
                r.get("flag_reason", "") if r["flag"] else "",
            )
            for r in filtered
        ]
        raw_df["net_volume_10d_dir"] = [
            with_tooltip(r.get("net_volume_10d_dir", "—") or "—",
                         f"Ratio: {r.get('net_volume_10d_ratio', 0)}% of total 10d vol" if r.get("net_volume_10d_dir") else "")
            for r in filtered
        ]
        
        for ccol in custom_columns:
            if ccol["id"] == "w52dist":
                col_key = f"custom_{ccol['id']}"
                raw_df[col_key] = [
                    with_tooltip(f"{r[col_key]:+.1f}%" if pd.notna(r.get(col_key)) else "—",
                                 f"52W High: {r.get('week52_high', 'N/A')}")
                    for r in filtered
                ]
            elif ccol["id"] == "w52lowdist":
                col_key = f"custom_{ccol['id']}"
                raw_df[col_key] = [
                    with_tooltip(f"{r[col_key]:+.1f}%" if pd.notna(r.get(col_key)) else "—",
                                 f"52W Low: {r.get('week52_low', 'N/A')}")
                    for r in filtered
                ]

        # Two markers ride on the ticker symbol itself, so both are readable
        # while scanning without their own columns being shown or scrolled
        # into view (each also has a plain column of its own):
        #   - Your Flag colour if you set one, otherwise Expert Take's colour,
        #     carrying a tooltip saying which it is and why. (It was Signal's
        #     until 2026-10-04: one verdict, one colour.)
        #   - Interested, a ★ -- deliberately not a colored ⭐, since the cell
        #     already spends color on the flag dot and a second colored glyph
        #     would read as another status.
        # Both sit TOGETHER in a leading marker group, inside one nowrap span.
        # The ticker column is narrow enough to wrap, and a star trailing the
        # symbol got pushed onto a third line of the cell -- and only on some
        # rows, depending on how long the symbol was, so the column looked
        # ragged. Keeping the two markers glued to each other means the cell
        # wraps at most once, in the same place, on every row.
        STAR_HTML = '<span title="Interested" style="font-size:15px;">★</span>'
        # Loaded here, before the ticker cell: its dot explains the Expert Take
        # verdict, and the Expert Take column below reuses the same dict.
        expert_views = _run_load("expert_views", load_expert_views)

        def _ticker_cell(r):
            link = (f'<a href="{tradingview_url(r["ticker"])}" '
                    f'target="_blank" rel="noopener noreferrer">{r["ticker"]}</a>')
            # Your manual flag wins the dot; otherwise it shows Expert Take.
            flag = r.get("flag", "")
            if flag in FLAG_EMOJI:
                emoji, reason = FLAG_EMOJI[flag], html.escape(f"Flag: {flag} (set by you)")
            else:
                emoji = EXPERT_TAKE_EMOJI.get(r.get("expert_take") or "Pending")
                why = expert_take_for_row(r, expert_views.get(r["ticker"], {}))
                reason = html.escape(f"Expert Take: {why['label']} — {'; '.join(why['reasons'])}"
                                     + (" (news FYI ⚑)" if why["news_noted"] else "")) if emoji else ""
            markers = []
            if emoji and reason:
                markers.append(f'<span title="{reason}">{emoji}</span>')
            elif emoji:
                markers.append(emoji)
            if r.get("interested"):
                markers.append(STAR_HTML)
            if not markers:
                return link
            return f'<span style="white-space:nowrap;">{" ".join(markers)}</span> {link}'
        raw_df["ticker_link"] = [_ticker_cell(r) for r in filtered]
        raw_df["company_name"] = [r.get("company_name", "—") for r in filtered]

        # Which enabled alert rules is each ticker currently matching?
        # Reuses the same preview engine the Alert Rules tab's "Run preview"
        # button uses, scoped to this market's own rows so ALL/US/INDIA/
        # per-ticker scope all resolve correctly without cross-market leakage.
        # Shown as a number (1, 2, 3...) rather than the full rule name to
        # keep the column compact -- numbers are assigned by each rule's
        # position in alerts_config.json, so they mean the same thing on
        # both the US and India tabs; the footer legend below spells out
        # what each number actually means.
        alert_rules_all = load_rules()
        numbered_rules = [r for r in alert_rules_all if r.get("enabled", True) and r.get("conditions")]
        rule_number = {r["id"]: i + 1 for i, r in enumerate(numbered_rules)}
        # Rule color -> number color, so the cell/legend builders below can
        # go straight from a bare int to a color without re-walking rules.
        number_color = {rule_number[r["id"]]: r.get("color") for r in numbered_rules}
        alert_matches = {}
        # alert_hits keeps the full preview item (rule name, conditions, and the
        # row the rule was evaluated against) so the AI-review payload can render
        # each firing rule with its live values, without re-running the engine.
        alert_hits = {}
        if alert_rules_all:
            for p in preview_rules(alert_rules_all, results)[0]:
                if p["is_true_now"]:
                    num = rule_number.get(p["rule_id"])
                    if num is not None:
                        alert_matches.setdefault(p["ticker"], []).append(num)
                        alert_hits.setdefault(p["ticker"], []).append(p)

        def _color_sort_key(n):
            # Green first, unset in the middle, red last -- within a bucket,
            # ascending by number (today's order).
            c = number_color.get(n)
            bucket = 0 if c == "green" else (2 if c == "red" else 1)
            return (bucket, n)

        def _colored_alert_cell(ticker):
            nums = alert_matches.get(ticker)
            if not nums:
                return "—"
            parts = []
            for n in sorted(nums, key=_color_sort_key):
                hex_color = RULE_COLOR_HEX.get(number_color.get(n))
                parts.append(f'<span style="color:{hex_color}">{n}</span>' if hex_color else str(n))
            return ", ".join(parts)

        raw_df["matched_alerts"] = [_colored_alert_cell(r["ticker"]) for r in filtered]

        _row_by_ticker = {r["ticker"]: r for r in filtered}

        def _expert_take_cell(ticker):
            v = expert_views.get(ticker, {})
            row_now = _row_by_ticker.get(ticker) or {}
            # The live verdict -- the same expert_take_for_row the filterable
            # row field uses, so the badge cannot disagree with the filter or
            # with the columns beside it.
            take = expert_take_for_row(row_now, v)
            verdict = take["verdict"]
            # With what to do: "🟢 Accumulate · Wait for strength" (owner, 2026-12-28).
            badge = f"{EXPERT_TAKE_EMOJI[verdict.title()]} {take['label']}"
            # ⚑: a material negative news item from the last 14 days, as FYI
            # (owner, 2026-11-01: news no longer changes the verdict; from
            # 2026-10-04 the flag meant news had lowered it one step).
            if take["news_noted"]:
                badge = f"{badge} ⚑"
            if is_pending_view(v):
                # The verdict stands without a write-up, but a failed one
                # should be visible at a glance, for 'Retry Failed'.
                badge = f"{badge} ⚠️"
            parts = [f"Decided by the columns: {'; '.join(take['reasons'])}"]
            if take.get("news_noted"):
                risk = take["news_risk"]
                parts.insert(0, f"⚑ News FYI (does not change the verdict) -- {risk['category']} "
                                f"({risk['date']}): {risk['quote']}")
            if is_pending_view(v) or not v:
                parts.append("No AI write-up yet -- use 'Retry Failed' or 'Re-analyze' above.")
            else:
                parts += [v.get("headline", ""), v.get("actionable_take", "")]
                age = _view_age_days(v)
                if age is not None and age > EXPERT_STALE_DAYS:
                    parts.append(f"[The write-up is {age:.0f} days old: the nightly job has not refreshed it.]")
                if v.get("verdict") and v["verdict"] != verdict:
                    parts.append(f"[Written for {v['verdict'].title()}; the columns now say {verdict.title()}.]")
                # What the write-up rests on: the material news window and/or
                # this quarter's checked results and guidance (prompt section 4).
                news_text = str(v.get("news_used") or "").strip()
                has_news = _expert_view_has_news({"news_used": news_text})
                if has_news:
                    parts.append(f"News used (last {EXPERT_NEWS_WINDOW_DAYS} days):\n{news_text}")
                if v.get("quarter_facts_used"):
                    parts.append("Also used: this quarter's results, guidance and analyst actions "
                                 "(see the Sentiment cell).")
                if not has_news and not v.get("quarter_facts_used"):
                    parts.append("News used: none found.")
                parts.append(f"As of: {v.get('as_of', 'unknown')}  |  Source: {v.get('news_source', '⚪ Unknown')}"
                             f"  |  Model: {v.get('model_used', '⚪ Unknown')}")
            return with_tooltip(badge, "\n\n".join(p for p in parts if p))

        raw_df["expert_take"] = [_expert_take_cell(r["ticker"]) for r in filtered]

        fundamentals = _run_load("fundamentals", load_fundamentals)
        def _fundamentals_cell(r):
            ticker = r["ticker"]
            v = fundamentals.get(ticker, {})
            earnings = v.get("earnings_summary", "N/A")
            guidance = v.get("future_guidance", "N/A")
            analyst = v.get("analyst_coverage", "N/A")
            reasoning = v.get("reasoning", "No evaluation available yet.")
            as_of = v.get("as_of", "unknown")
            news_source = v.get("news_source", "⚪ Unknown")
            model_used = v.get("model_used", "⚪ Unknown")

            # The row's own label (stock_data.apply_view_fields_to_rows -> sentiment_for_row, 2026-11-29): the Stage
            # export's Curr Result + Curr Mgmt plus the AI view's signals at small weights, or the guarded AI value when the
            # export has no word for the stock. Computed here only for a row that somehow lacks it.
            detail = r.get("sentiment_detail") or sentiment_for_row(r, v)
            sentiment, flag = detail["label"], detail["flag"]
            from_export = detail["basis"] == "export"
            note = sentiment_flag_note(flag, as_of)
            if note:
                reasoning = f"{reasoning}\n\n{note}"

            if sentiment == "Positive":
                color = "#00C853"
                label = "🐂 Bullish"
            elif sentiment == "Negative":
                color = "#FF5252"
                label = "🐻 Bearish"
            elif sentiment == "Neutral":
                color = None
                # "Nothing solid found" and "genuinely balanced" are different
                # claims and used to render identically -- see NO_EVIDENCE in
                # _validate_sentiment. Only the AI rule can say it.
                label = "⚖️ Neutral (no hard evidence)" if flag == "NO_EVIDENCE" and not from_export else "⚖️ Neutral"
            else:
                color = None
                label = "⚪ Unknown (STALE)" if flag == "STALE" else (
                    "⚪ Unknown (NO DATA)" if flag == "NO_DATA" else (
                        "⚪ Unknown (QUARTER UNCONFIRMED)" if flag == "STALE_QUARTER" else "⚪ Unknown"
                    )
                )

            # The guidance/outlook tag rides next to the label so the strongest
            # input (rule 7: guidance outranks the quarter) is visible without
            # hovering. Not for a stale or data-less view: that guidance is
            # no longer current, and the label already says so.
            if from_export:
                # The AI signals that counted, in short form (at most three); the result and management words
                # have columns of their own beside this one.
                _short = {"Guidance raised": "Guidance ↑", "Guidance lowered": "Guidance ↓",
                          "Guidance above consensus": "Guide > est.", "Guidance below consensus": "Guide < est.",
                          "Outlook improving": "Outlook ↑", "Outlook cautious": "Outlook ↓",
                          "Beat consensus estimates": "Beat est.", "Missed consensus estimates": "Missed est."}
                # A combined guidance driver ("Guidance lowered + below consensus") shows its first part.
                _sig = [d.rsplit(" (", 1)[0].split(" + ")[0] for d in detail["drivers"]
                        if not d.startswith(("Results ", "Management ", "News: "))]
                # A material news event leads the tag: it is the surprise the two export columns do not show.
                _news_tags = ["News ↑" if n["points"] > 0 else "News ↓" for n in detail.get("news") or []]
                tag = " · ".join((_news_tags + [_short.get(x, x.split(" by ")[0]) for x in _sig])[:3])
            else:
                tag = "" if flag in ("STALE", "STALE_QUARTER", "NO_DATA") else evidence_tag(v)
            outlook_line = ""
            if v.get("outlook_tone") and v.get("outlook_quote"):
                outlook_line = f"Outlook: {v['outlook_tone']} — {v['outlook_quote']}\n\n"
            # What decided the label, and on the AI basis the model's own call when it differs -- the code decides
            # from the extracted facts, so the reasoning text can argue for another label.
            decided_line = ""
            if detail["drivers"]:
                decided_line = f"Decided by: {'; '.join(detail['drivers'])}"
                if from_export:
                    decided_line += f" = {detail['points']:+d} (+2 or more Positive, -2 or less Negative)"
                decided_line += "\n\n"
            if from_export and flag in ("STALE", "STALE_QUARTER", "NO_DATA"):
                decided_line += "The AI facts below were set aside (see the note under Reasoning).\n\n"
            if detail["trend"]:
                decided_line += f"Vs last quarter (shown, not counted): {'; '.join(detail['trend'])}\n\n"
            for _n in detail.get("news") or []:
                decided_line += f"{_n['text']} ({_n['points']:+d}): {_n.get('quote') or ''}\n\n"
            if detail.get("not_counted"):
                decided_line += f"Found but not counted: {'; '.join(detail['not_counted'])}\n\n"
            if not from_export and v.get("model_sentiment") and v.get("model_sentiment") != v.get("sentiment"):
                decided_line += (f"(The model alone said {v['model_sentiment']}; the evidence rule decides.)\n\n")
            # The reported quarter's facts. Sales is context only; a profit change
            # beyond the threshold, or a beat/miss, can tip a tie (see "Decided by").
            _ctx = []
            for _key, _word in (("revenue_yoy_pct", "Sales"), ("profit_yoy_pct", v.get("profit_metric") or "Profit")):
                if isinstance(v.get(_key), (int, float)) and not isinstance(v.get(_key), bool):
                    _ctx.append(f"{_word} {v[_key]:+.0f}% YoY")
            if v.get("results_vs_estimate") in ("beat", "miss", "inline"):
                _ctx.append(f"{v['results_vs_estimate']} vs estimates")
            if _ctx:
                decided_line += f"Reported quarter: {' · '.join(_ctx)}\n\n"
            # On the export basis the reasoning is the AI rule's own case and can argue for another label
            # (fundamentals_eval.reasoning_note): say so, or the hover reads as a contradiction.
            _rnote = reasoning_note(detail)
            reasoning_head = f"Reasoning ({_rnote})" if _rnote else "Reasoning"
            tooltip_esc = html.escape(
                f"{decided_line}Earnings: {earnings}\n\nGuidance: {guidance}\n\n{outlook_line}"
                f"Analyst Coverage: {analyst}\n\n{reasoning_head}: {reasoning}\n\n"
                f"As of: {as_of}  |  Source: {news_source}  |  Model: {model_used}"
            )
            title_attr = tooltip_esc.replace("\n", "&#10;")
            body_html = tooltip_esc.replace("\n", "<br>")
            label_html = (
                f'<span style="color:{color};font-weight:500">{html.escape(label)}</span>'
                if color else html.escape(label)
            )
            if tag:
                label_html += f' <span style="font-size:0.85em;opacity:0.8">· {html.escape(tag)}</span>'
            return (
                f'<details style="display:inline-block" title="{title_attr}">'
                f'<summary style="cursor:help">{label_html}</summary>'
                f'<div style="font-size:11px;font-weight:400;line-height:1.5;'
                f'white-space:normal;margin-top:4px;">{body_html}</div>'
                f'</details>'
            )

        raw_df["fundamentals"] = [_fundamentals_cell(r) for r in filtered]
        # Stage Analysis: the cell is the label, the hover is the previous stage, how
        # long this one has run and the upload date. A ticker no upload covers shows a
        # dash (a missing value, not a stage called None).
        raw_df["stage"] = [with_tooltip(stage_label(r), stage_tooltip(r), nowrap=True) for r in filtered]
        for _stage_key in ("stage_mom", "cheat_entry", "pead", "stage_vol",
                           "curr_result", "curr_mgmt", "prev_result", "prev_mgmt",
                           "wrap_s2_status", "wrap_rs_band", "wrap_rs_trend", "wrap_board", "wrap_sector",
                           "wrap_industry", "wrap_asm", "wrap_s2_start", "wrap_result_date"):
            raw_df[_stage_key] = [r.get(_stage_key) or "—" for r in filtered]
        _scan_groups_now = settings.get("scan_groups")
        raw_df["scans"] = [scans_cell(r, _scan_groups_now) for r in filtered]
        for _list_key in WRAP_LIST_CELLS:
            raw_df[_list_key] = [wrap_list_cell(r, _list_key) for r in filtered]
        # Conviction (conviction.py): the grade, with what made it on hover.
        # The hover names Sentiment's own parts under its line (conviction_hover).
        raw_df["conviction"] = [
            with_tooltip(r["conviction"], conviction_hover(r), nowrap=True) if r.get("conviction") else "—"
            for r in filtered]

        # Column visibility/order is chosen ONCE via the shared sidebar
        # picker (render_shared_column_picker) and passed in, so US and
        # India always show identical columns in identical order.
        # Guard: only select columns that actually exist in raw_df. New columns
        # won't be present in a snapshot built before this code was deployed;
        # selecting a missing column raises KeyError rather than showing blanks.
        safe_keys = [k for k in visible_keys if k in raw_df.columns and k not in ("ticker_link", "last_close")]
        df = raw_df[["ticker_link", "last_close"] + safe_keys].copy()

        # Deduplicate column names (append space) to prevent pandas Styler
        # crashing in to_html() when non-unique columns are present.
        raw_cols = ["Ticker", "Last"] + [label_by_key[k] for k in safe_keys]
        seen = set()
        dedup_cols = []
        for c in raw_cols:
            while c in seen:
                c = c + " "
            seen.add(c)
            dedup_cols.append(c)
        df.columns = dedup_cols
        if "Company Name" in df.columns:
            df["Company Name"] = df["Company Name"].fillna("—")
        if "Trend" in df.columns:
            df["Trend"] = df["Trend"].fillna("—")
        if "Index" in df.columns:
            df["Index"] = df["Index"].fillna("—")

        # CSV export built straight from `filtered` (plain values, pre-HTML)
        # rather than scraping raw_df's with_tooltip()-wrapped cells -- those
        # mix the visible label and the tooltip explanation in one HTML
        # string, so reversing that reliably would mean re-deriving each
        # column's plain value anyway. Every key here is already a plain
        # field on the row dict (flag/note/expert_take are attached earlier
        # in this function; trend/tech_uptrend/etc. come straight from
        # stock_data.py) except Sentiment and Alerts, which get the exact
        # same one-line lookups _fundamentals_cell/the alert-matching loop
        # above already use, minus the badge/tooltip formatting.
        def _export_value(r, key):
            if key == "company_name":
                return r.get("company_name", "")
            if key == "index_name":
                return r.get("index_name", "")
            if key == "tech_uptrend_label":
                return "Yes" if r.get("tech_uptrend") else "No"
            if key == "stage":
                return stage_label(r) if r.get("stage") else ""
            if key == "scans":
                return ", ".join(r.get("scans") or [])
            if key in WRAP_LIST_CELLS:
                return ", ".join(r.get(key) or [])
            if key == "interested_label":
                return "Yes" if r.get("interested") else "No"
            if key == "vstop_change":
                return vstop_change_str(r)
            if key == "fundamentals":
                # The row's label, what the table shows (sentiment_for_row: the export's words plus the AI's hard
                # events, or the guarded AI value) -- never v["sentiment"], which disagreed with the screen. Bare
                # label with no flag suffix: keeps this column's domain to Positive/Negative/Neutral/Unknown so
                # downstream exact-match filters keep working.
                return r.get("sentiment") or sentiment_for_row(r, fundamentals.get(r["ticker"], {}))["label"]
            if key == "matched_alerts":
                return ", ".join(str(n) for n in sorted(alert_matches.get(r["ticker"], [])))
            return r.get(key)

        export_df = pd.DataFrame([
            {
                "Ticker": r["ticker"],
                "Last": r.get("last_close"),
                **{label_by_key[k]: _export_value(r, k) for k in visible_keys if k in label_by_key},
            }
            for r in filtered
        ])
        st.download_button(
            "⬇ Download table (CSV)",
            data=export_df.to_csv(index=False),
            file_name=f"{market}_watchlist_{date.today()}.csv",
            mime="text/csv",
            key=f"download_csv_{market}",
        )

        price_cs = [c for c in price_cols(labels) if c in df.columns]
        ratio_cs = [c for c in ratio_cols() if c in df.columns]
        pct_cols = [c for c in PCT_COLS if c in df.columns]
        vol_cols = [c for c in VOLUME_COLS if c in df.columns]

        # Custom columns pick their own display format (see FORMAT_CHOICES)
        # at creation time -- bucket their labels the same way the built-in
        # columns above are bucketed, so they get consistent formatting
        # rather than pandas' raw float repr.
        custom_price_cs, custom_pct_cs, custom_number_cs = [], [], []
        for col in custom_columns:
            if not col.get("enabled", True):
                continue
            label = col["name"]
            if label not in df.columns:
                continue
            fmt = col.get("format", "number")
            if fmt == "price":
                custom_price_cs.append(label)
            elif fmt == "percent":
                if col["id"] not in ("w52dist", "w52lowdist"):
                    custom_pct_cs.append(label)
            else:
                custom_number_cs.append(label)

        styled = (
            df.style
            .hide(axis="index")
            .apply(lambda row: style_row(row, labels), axis=1)
            # First, for every column: a blank shows as "—". The formats below
            # replace it for their own columns; a TEXT column with no format of
            # its own (Reported Qtr, VStop Dir) used to print "nan" for a stock
            # without the value (7 cells on 2026-11-15).
            .format(na_rep="—")
            .format(_price_fmt, subset=price_cs + custom_price_cs, na_rep="—")
            .format("{:.1f}", subset=ratio_cs, na_rep="—")
            .format("{:,.0f}", subset=vol_cols, na_rep="—")
        )
        if custom_number_cs:
            styled = styled.format("{:.2f}", subset=custom_number_cs, na_rep="—")
        all_pct_cols = pct_cols + custom_pct_cs
        if all_pct_cols:
            styled = styled.format(lambda v: f"{v:+.1f}%" if pd.notna(v) else "—", subset=all_pct_cols)
        perf_pct_cols = [c for c in PERF_PCT_COLS if c in df.columns]
        if perf_pct_cols:
            styled = styled.format(lambda v: f"{v:+.0f}%" if pd.notna(v) else "—", subset=perf_pct_cols)
        rel_pct_cs = [c for c in REL_PCT_COLS if c in df.columns]
        if rel_pct_cs:
            styled = styled.format(lambda v: f"{v:+.1f}%" if pd.notna(v) else "—", subset=rel_pct_cs)
        dist_pct_cs = [c for c in DIST_PCT_COLS if c in df.columns]
        if dist_pct_cs:
            styled = styled.format(lambda v: f"{v:.1f}%" if pd.notna(v) else "—", subset=dist_pct_cs)
        ratio_pct_cs = [c for c in RATIO_PCT_COLS if c in df.columns]
        if ratio_pct_cs:
            styled = styled.format(lambda v: f"{v:+.1%}" if pd.notna(v) else "—", subset=ratio_pct_cs)
        count_cs = [c for c in COUNT_COLS if c in df.columns]
        if count_cs:
            styled = styled.format("{:,.0f}", subset=count_cs, na_rep="—")
        one_dec_cs = [c for c in ONE_DECIMAL_COLS if c in df.columns]
        if one_dec_cs:
            styled = styled.format("{:.1f}", subset=one_dec_cs, na_rep="—")
        # Built-in definitions last, so they win: a custom column hand-edited to a
        # built-in's name (A09) would otherwise relabel that column's tooltip.
        header_tooltips = {**custom_column_tooltips(custom_columns), **column_definitions(settings, labels)}
        table_html = add_header_tooltips(sticky_header_html(styled), header_tooltips)
        st.markdown(table_html, unsafe_allow_html=True)

        # Footer legend: spell out what each number in the Alerts column
        # actually means, so you don't have to jump to the Alert Rules tab
        # to remember what e.g. "2" refers to.
        if "Alerts" in df.columns and alert_matches:
            used_numbers = {n for nums in alert_matches.values() for n in nums}
            metric_labels_market = {v: k for k, v in filterable_metrics.items()}
            # All rules, so a condition referencing a disabled alert still
            # resolves to its name instead of a bare id (see describe_filter).
            rule_by_id_market = {r["id"]: r for r in alert_rules_all}
            legend_bits = []
            legend_dot = {"green": "🟢 ", "red": "🔴 "}
            for r in numbered_rules:
                num = rule_number[r["id"]]
                if num in used_numbers:
                    name = r.get("name") or "(unnamed)"
                    dot = legend_dot.get(r.get("color"), "")
                    legend_bits.append(f"{dot}**{num}** = {name} — {describe_chain(r['conditions'], metric_labels_market, rule_by_id_market)}")
            if legend_bits:
                st.caption("Alert legend: " + " · ".join(legend_bits))

        # Pull one or more rows out as markdown to hand to a chat assistant.
        # This lives below the table rather than in the table: the table is a
        # static HTML block (see sticky_header_html), so it can't host a real
        # per-row button. st.code's built-in copy icon does the clipboard work
        # with no JS, and the same string feeds the download button.
        with st.expander("🧠 Copy / download tickers for AI review", expanded=False):
            ai_sel = st.multiselect(
                "Tickers", [r["ticker"] for r in filtered],
                default=[filtered[0]["ticker"]],
                key=f"ai_review_tickers_{market}",
            )
            # Guard on the resolved rows, not the raw selection: Streamlit
            # already drops selections that fall out of `options`, but this way
            # the builder is never handed an empty list whatever the widget does.
            ai_rows = [r for r in filtered if r["ticker"] in ai_sel]
            if not ai_rows:
                st.caption("Pick at least one ticker.")
            else:
                ai_payload = build_ai_review_payload(
                    ai_rows,
                    market=market,
                    settings=settings,
                    labels=labels,
                    visible_keys=safe_keys,
                    label_by_key=label_by_key,
                    definitions=header_tooltips,
                    export_value=_export_value,
                    expert_views=expert_views,
                    fundamentals=fundamentals,
                    alert_hits=alert_hits,
                    metric_labels={v: k for k, v in filterable_metrics.items()},
                    # All rules, not just numbered_rules: a condition can
                    # reference another alert by id, and describe_filter falls
                    # back to printing the raw id when that rule is missing --
                    # which is exactly what happens to a disabled one.
                    rule_by_id={r["id"]: r for r in alert_rules_all},
                )
                st.caption(f"{len(ai_rows)} ticker(s) · ~{max(1, len(ai_payload) // 1024)} KB")
                st.code(ai_payload, language="markdown", wrap_lines=True, height=400)
                # From ai_rows, not ai_sel, so the filename can't disagree with
                # the caption and payload when a selection stops resolving.
                stem = (ai_rows[0]["ticker"].replace(".", "_") if len(ai_rows) == 1
                        else f"{market}_{len(ai_rows)}_tickers")
                st.download_button(
                    "⬇ Download .md",
                    data=ai_payload,
                    file_name=f"{stem}_{date.today()}.md",
                    mime="text/markdown",
                    key=f"ai_review_dl_{market}",
                )
    else:
        st.info("No tickers match the current filters.")

    # `results` (not just the filtered rows) so the alert rules behind the
    # per-ticker re-analyze button resolve over the whole market, exactly as
    # they do in the nightly job.
    if hidden:
        _k = f"ev_exp_{market}"   # keep the expander's open state (see above)
        if _k in st.session_state:
            st.session_state[_k] = st.session_state[_k]
    else:
        render_expert_view_expander(market, filtered, settings, results=results)

    st.caption(
        f"Mansfield RS = ((price/{bench} ratio today ÷ SMA of that ratio, n) − 1) × 100. "
        "Positive = outperforming the benchmark's trend, negative = underperforming. "
        "WEMA = weekly EMA, DSMA = daily SMA. "
        f"VStop-W = weekly Volatility Stop (ATR stop-and-reverse system, "
        f"length={settings['vstop_length']}, factor={settings['vstop_factor']}, "
        f"{'TradingView-exact engine, Source=close' if settings.get('vstop_mode', 'tv') == 'tv' else 'legacy app engine'}"
        f"{', incl. in-progress week (matches TradingView)' if settings.get('vstop_include_incomplete_week', True) else ', completed weeks only'}) — not independently "
        "cross-checked against your chart the way RS/RSI were, so compare a few readings before relying "
        "on it. Trend = a 5-level read (Strong Uptrend / Uptrend / Mixed / Downtrend / Strong Downtrend). "
        "Uptrend requires ALL of: price above the slow WEMA, that WEMA's "
        f"{settings.get('trend_slope_lookback', 3)}-week slope rising, fast WEMA above slow WEMA (e.g. 10 "
        "WEMA > 40 WEMA), and weekly RS positive (when available); Downtrend requires all four bearish, and "
        "anything in between is Mixed; a condition too close to call doesn't vote (neutral bands in "
        "Settings). 'Strong' additionally requires price within "
        f"{settings.get('trend_near_high_low_pct', 0.10) * 100:.0f}% of its 52-week high/low AND 10D median "
        f"volume ≥ {settings.get('trend_volume_ratio', 1.0)}× the 100D median — its own parameters, "
        "editable in Settings, independent of Vol Trend/Tech Uptrend below — a sort/filter aid, not a "
        "precise signal. "
        "52W High/Low = trailing 12-month intraday extremes. Vol 10D/100D = average daily share volume "
        "over the last 10 / 100 trading days. % Chg = 1-day close-to-close change. Vol Trend classifies "
        f"10D-vs-100D MEDIAN daily volume as Exploding (≥{settings.get('volume_explode_ratio', 1.4)}×), "
        f"Declining (≤{settings.get('volume_decline_ratio', 0.7)}×), or In-line — thresholds editable in "
        "Settings. Tech Uptrend = close above the weekly VStop (pointing Up for more than "
        f"{settings.get('tech_uptrend_min_vstop_weeks', 3)} weeks) AND close above the slow WEMA AND 10D "
        f"median volume > {settings.get('tech_uptrend_volume_ratio', 0.3)}× the 100D median — its own volume "
        "ratio, independent of Vol Trend's. Volume tests use median days so a results-day spike doesn't "
        "skew them. All "
        "values shown to 1 decimal. Use 'Columns to show' above the table to hide/show columns. Edit any "
        "of these parameters via Settings in the sidebar."
    )


# ============================================================
# APP LAYOUT
# ============================================================

# Data comes from the PRIVATE data repo (github_sync.DATA_REPO_DEFAULT), not from
# this app's checkout: the code repo is public and tracks no JSON. On a fresh
# container every data file is missing, so download them BEFORE the first load
# below -- load_watchlists() and friends create an empty default for a missing
# file, and the next save would push those blanks over the real data. If the
# download fails, stop here rather than render (and later save) empties.
# SKIP_GITHUB_PULL: local runs and AppTest already have the files.
if not os.environ.get("SKIP_GITHUB_PULL"):
    try:
        _data_token, _data_repo, _data_branch = get_data_repo_config(st.secrets)
        _boot_ok, _boot_missing, _boot_note = bootstrap_data_files(_data_token, _data_repo, _data_branch)
    except Exception as _e:
        _boot_ok, _boot_missing, _boot_note = False, [], f"unexpected error: {_e}"
    if not _boot_ok:
        st.error(
            f"Could not load the app's data from the private data repo ({_boot_note}). "
            "Check the DATA_REPO_TOKEN secret: it needs Contents read/write on the data repo. "
            "Nothing was created or saved."
        )
        st.stop()

# Read every user-data file once, up front. The loaders raise DataFileError on
# a file that exists but will not parse, instead of returning an empty default
# that would render as "you have no watchlists / no rules / no notes" and let
# the next save push that emptiness to the data repo. Doing it here means the
# failure names the file and stops, rather than surfacing as a stack trace
# somewhere mid-tab. Regenerable state (alert_state.json) is not in this list:
# it falls back to empty by design.
try:
    for _preflight in (load_settings, load_markets_registry, load_watchlists, load_interested,
                       load_watchlist_groups, load_ticker_index, load_rules, load_custom_filters,
                       load_custom_columns, load_ticker_notes, load_column_prefs_full,
                       # The two AI stores too. They are regenerable, but only by
                       # hours of API time, and the refresh loops rewrite the whole
                       # file from what they loaded -- so a corrupt one must stop
                       # here with its name, not surface as a stack trace mid-tab.
                       load_expert_views, load_fundamentals,
                       # An upload is not regenerable without the CSV it came from.
                       load_stage_analysis):
        _preflight()
except DataFileError as _e:
    st.error(f"{_e}")
    st.stop()

if "refresh_token" not in st.session_state:
    st.session_state.refresh_token = 0
    st.session_state.refresh_nonce = uuid.uuid4().hex
watchlists_now = load_watchlists()
settings_now = load_settings()

st.sidebar.title("Stock Watchlist")
sb1, sb2 = st.sidebar.columns(2)
if sb1.button("Refresh Data", type="primary", width="stretch"):
    with st.spinner("Fetching latest prices & updating snapshot..."):
        _short_history = {}
        combined, as_of, per_market = fetch_all_markets(watchlists_now, settings=settings_now,
                                                        short_history=_short_history)
        # Keep last-known rows for anything Yahoo would not return, rather than
        # persisting the gap as though those tickers no longer exist. A single
        # throttled click once cut India from 30 rows to 4 and pushed it.
        #
        # From the data repo's copy, not just the container's: in the evening
        # Yahoo serves most tickers older than the stored row (95 of 147 on
        # 2026-09-16), so the "last-known" rows are most of what gets pushed
        # below, under a fresh generated_at that beats any workflow commit this
        # container had not pulled yet. See github_sync.refresh_snapshot_from_repo.
        _sync_token, _sync_repo, _sync_branch = get_data_repo_config(st.secrets)
        if _sync_token and _sync_repo and not os.environ.get("SKIP_GITHUB_PULL"):
            refresh_snapshot_from_repo(_sync_token, _sync_repo, _sync_branch)
        _prev_rows = (load_data_snapshot() or {}).get("per_market") or {}
        # Same two guards the scheduled refresh applies, in the same order --
        # the Refresh Data button hits the identical Yahoo behaviour, and the
        # 2026-08-29 row-collapse this protects against was itself a UI click.
        per_market, _stale_rows = reject_stale_rows(per_market, _prev_rows)
        per_market, _recovered = fill_snapshot_gaps(per_market, _prev_rows, watchlists_now)
        combined = [r for mkt_rows in per_market.values() for r in mkt_rows]
        # Both guards above substitute STORED rows, whose flags/notes/AI fields
        # are frozen at that snapshot's fetch -- and this result is pushed. See
        # the same call in _apply_watchlist_tickers and in refresh_data.py.
        enrich_rows(combined, settings_now)
        if _recovered:
            _n = sum(len(v) for v in _recovered.values())
            st.sidebar.warning(
                f"Yahoo returned no data for {_n} ticker(s) this refresh — kept their "
                "last-known values rather than dropping them. Check the 'Data Thru' "
                "column, and refresh again later for current prices."
            )
        _persist_and_serve(per_market, as_of, settings_now, short_history=_short_history)
        token, repo, branch = get_data_repo_config(st.secrets)
        if token and repo:
            ok, msg = push_all_config(token, repo, branch, filenames=["data_snapshot.json", "ticker_index.json"], message=f"Refresh data snapshot via UI ({as_of})")
            if ok:
                st.toast(f"✓ Refreshed {len(combined)} tickers & updated GitHub snapshot!")
            else:
                st.sidebar.warning(
                    f"Refreshed {len(combined)} tickers locally, but the GitHub snapshot push failed: {msg}. "
                    "Click **Push to GitHub** in the Alert Rules tab to retry, so the next redeploy can't revert to the old snapshot."
                )
        else:
            st.toast(f"✓ Refreshed live prices for {len(combined)} tickers!")
        _bump_refresh()
        st.rerun()

if "last_refresh_summary" in st.session_state:
    s = st.session_state["last_refresh_summary"]
    counts_str = " · ".join(f"{mkt}: {n}" for mkt, n in s["per_market_counts"].items())
    st.sidebar.caption(f"Last refresh: {s['as_of']}  \n{counts_str} ({s['total']} total)")

if sb2.button("⚙️ Settings", width="stretch"):
    settings_dialog()

# Move stocks between watchlists (owner, 2026-11-20): the grid is a dialog, see move_stocks_dialog.
if st.sidebar.button("🔀 Move stocks between watchlists", key="mv_open", width="stretch"):
    reset_move_state()
    move_stocks_dialog()
_mv_flash = st.session_state.pop("_mv_flash", None)
if _mv_flash:
    (st.sidebar.success if _mv_flash[0] == "ok" else st.sidebar.error)(_mv_flash[1])
# Edit theses (owner, 2026-12-20): a grid of a watchlist's theses, see edit_theses_dialog.
if st.sidebar.button("📝 Edit theses", key="th_open", width="stretch"):
    reset_thesis_state()
    edit_theses_dialog()
_th_flash = st.session_state.pop("_th_flash", None)
if _th_flash:
    st.sidebar.success(_th_flash[1])
_show_flash("sidebar", st.sidebar)   # the Settings dialog's watchlist rename / add

# Send to Claude chat (owner, 2026-11-11): starts the workflow that publishes to the research library's database
# (github_sync.MCP_PUBLISH_WORKFLOWS), so a stock added here shows up there in minutes instead of at the Worker's
# next tick. Manual only. The workflows read the DATA REPO, so pending config edits (a watchlist just saved) go
# there first.
_mcp_kind = st.sidebar.selectbox(
    "Send to Claude chat", list(MCP_PUBLISH_WORKFLOWS), key="mcp_publish_kind",
    format_func=lambda k: MCP_PUBLISH_WORKFLOWS[k][1],
    help="Refresh Data only updates this app and the data repo. This starts the job that sends the data to the "
         "database Claude chat reads. If one is already running, yours waits behind it.")
if st.sidebar.button("Send now", key="mcp_publish_go", width="stretch"):
    _mcp_ok, _mcp_msg = True, ""
    if not os.environ.get("SKIP_GITHUB_PULL"):
        _mcp_pending = unpushed_config_files()
        _mcp_token, _mcp_repo, _mcp_branch = get_data_repo_config(st.secrets)
        if _mcp_pending and _mcp_token and _mcp_repo:
            _mcp_ok, _mcp_msg = push_all_config(_mcp_token, _mcp_repo, _mcp_branch, filenames=_mcp_pending,
                                                message=f"Update {', '.join(_mcp_pending)} via app")
            if not _mcp_ok:
                _mcp_msg = f"Your edits to {', '.join(_mcp_pending)} could not be saved to GitHub first ({_mcp_msg})."
    if _mcp_ok:
        _mcp_ok, _mcp_msg = start_mcp_publish(_mcp_kind, st.secrets)
        _mcp_msg = ("Started. It waits behind any run in progress and reaches Claude chat a few minutes after it ends."
                    if _mcp_ok else f"Could not start it: {_mcp_msg}")
    (st.sidebar.success if _mcp_ok else st.sidebar.error)(_mcp_msg)
render_logout_button()

# Resolve this run's per-market data WITHOUT ever hitting yfinance on a plain
# login/reload. A live fetch is allowed ONLY after an explicit trigger
# (the Refresh Data button, or saving a watchlist) -- both of
# which set refresh_token > 0. Saving calc Settings is NOT one of them despite
# what this comment used to claim: the Settings dialog only calls save_settings,
# which leaves refresh_token alone. What a settings change actually does is fail
# snapshot_is_usable's settings comparison, so the app serves the last-known rows
# with the "out of date" warning until you click Refresh Data yourself.
# At refresh_token == 0 we always serve the
# on-disk snapshot (data_snapshot.json, built by the GitHub Actions data
# refresh); if it's missing or stale we still serve its rows and ask the user
# to click Refresh Data instead of silently re-fetching on every page load.
#
# A freshly-persisted result (Refresh button / watchlist save) is stashed in
# session state so the rerun that follows those actions serves that exact
# result -- no duplicate fetch on top of the one the action already did.
# Pull the newest generated files from the private data repo before anything
# reads them (missing files were already downloaded by the bootstrap above).
#
# Workflows keep committing these files to the data repo while a container runs,
# and nothing tells the container. Freshness used to ride on redeploys of the
# code repo checkout -- when redeploys stopped firing (2026-09-06 to 2026-09-09)
# the dashboard silently served three-day-old AI verdicts while every workflow
# kept running green. Now the files aren't in the checkout at all, so this pull
# is the only way new results reach a running app. Rate-limited internally to one check per SYNC_MIN_INTERVAL_SECONDS, so
# calling it on every rerun is cheap, and it never raises -- a failed sync
# leaves the app running on whatever it already had.
try:
    _gh_token, _gh_repo, _gh_branch = get_data_repo_config(st.secrets)
    if os.environ.get("SKIP_GITHUB_PULL"):
        # Local runs and AppTest: the pull rewrites tracked JSON in a working
        # tree (data_snapshot.json and friends then show up in git status).
        _pulled, _pull_note = [], "skipped (SKIP_GITHUB_PULL set)"
    else:
        _pulled, _pull_note = pull_generated_files(_gh_token, _gh_repo, _gh_branch)
    if _pulled:
        print(f"[data sync] refreshed from GitHub: {', '.join(_pulled)}")
except Exception as _e:                                  # never break the page
    _pulled, _pull_note = [], f"sync failed: {_e}"

using_snapshot = False
snapshot_warning = None
snapshot = load_data_snapshot()
served = st.session_state.get("_served_snapshot")
# The in-memory result of this session's own Refresh Data / watchlist save is a
# fallback, not a pin. It used to be served on EVERY later run and never
# cleared, so a session that had clicked Refresh Data ignored every later
# snapshot -- the hourly workflow's and pull_generated_files' updates landed on
# disk but never on screen, and after 6h the sidebar blamed the refresh job.
# Now it is used only while the file is OLDER than it (the write failed, or has
# not been re-read yet); once the file has caught up, this session goes back to
# reading the file like any other, including resetting refresh_token so it
# doesn't drop into the live-fetch path below.
if served:
    def _stamp(value):
        try:
            return datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return None
    _served_stamp = _stamp(served[2]) if len(served) > 2 else None
    _disk_stamp = _stamp((snapshot or {}).get("generated_at"))
    if _served_stamp and _disk_stamp and _disk_stamp >= _served_stamp:
        st.session_state.pop("_served_snapshot", None)
        st.session_state.refresh_token = 0
        served = None
    else:
        as_of, per_market = served[0], served[1]
        using_snapshot = True

if st.session_state.refresh_token == 0 and not using_snapshot:
    if snapshot and snapshot_is_usable(snapshot, watchlists_now, settings_now):
        as_of = snapshot["as_of"]
        # Filter the snapshot to only include the tickers currently in the watchlist
        filtered_per_market = {}
        for mkt in watchlists_now.keys():
            wl = set(watchlists_now.get(mkt, []))
            filtered_per_market[mkt] = [r for r in snapshot["per_market"].get(mkt, []) if r.get("ticker") in wl]
        per_market = filtered_per_market
        using_snapshot = True
    elif snapshot and snapshot.get("per_market"):
        # Snapshot exists but is stale (settings/code changed or a ticker was
        # added via GitHub since it was built). Still show the last-known data
        # rather than fetching at login; prompt the user to refresh.
        as_of = snapshot["as_of"]
        filtered_per_market = {}
        for mkt in watchlists_now.keys():
            wl = set(watchlists_now.get(mkt, []))
            filtered_per_market[mkt] = [r for r in snapshot["per_market"].get(mkt, []) if r.get("ticker") in wl]
        per_market = filtered_per_market
        using_snapshot = True
        # Say WHICH kind of staleness. A calc-settings change is worse than a
        # missing ticker: the column headers come from the CURRENT settings
        # (e.g. "50 WEMA") while the values were computed under the old ones
        # (40), so the table is mislabelled, not just old.
        _changed = calc_settings_diff(snapshot.get("settings"), settings_now)
        if _changed:
            snapshot_warning = (
                "Data snapshot was computed with different calculation settings — "
                + "; ".join(f"`{k}`: {a} → {b}" for k, (a, b) in _changed.items())
                + ". Column headers show the NEW settings but the values are from the OLD ones. "
                "Click **Refresh Data** to recompute."
            )
        else:
            snapshot_warning = (
                "Data snapshot is out of date (calculation code changed, or a watchlist ticker has no row). "
                "Showing last-known data — click **Refresh Data** to recompute."
            )
    else:
        # No snapshot at all (a fresh container whose bootstrap had none to download). as_of must still be set:
        # the sidebar caption below reads it, and leaving it unset raised NameError and stopped the page right
        # after this warning, so the Refresh Data button the warning points at was the only thing left working.
        as_of = None
        per_market = {}
        using_snapshot = True
        snapshot_warning = "No data snapshot found. Click **Refresh Data** to load the latest prices."

if not using_snapshot:
    # Only reachable when refresh_token > 0 -- i.e. after an explicit trigger.
    # Filter out pipeline/UI settings so changing a news model, sentiment
    # model, or note dropdown labels doesn't bust the cache and trigger a
    # live fetch when refresh_token > 0
    _calc_settings = calc_settings(settings_now)

    as_of, per_market = cached_fetch_all(
        st.session_state.refresh_nonce,
        json.dumps(watchlists_now, sort_keys=True),
        json.dumps(_calc_settings, sort_keys=True),
    )

if snapshot_warning:
    st.warning(snapshot_warning)

# fetch_all_markets() already applies custom columns on the live-fetch path,
# but the snapshot path loads raw JSON straight off disk and never touches
# them -- if a custom column was added/edited any time after that morning's
# snapshot was generated (data-refresh.yml runs a few times a day), its key is
# simply missing from snapshot rows. That caused a real KeyError (column
# picker/visible_keys referenced a key that didn't exist in the dataframe).
# Re-applying here, unconditionally, is cheap (plain arithmetic) and makes
# custom columns always reflect the CURRENT formula regardless of when the
# snapshot was built or whether this run used it at all.
custom_columns_now = load_custom_columns()
ticker_notes_now = load_ticker_notes()
from stock_data import load_interested as _load_interested_now
interested_now = _load_interested_now()
fundamentals_now_global = load_fundamentals()
expert_views_now_global = load_expert_views()
stage_analysis_now = load_stage_analysis()
for _market_rows in per_market.values():
    apply_custom_columns_to_rows(_market_rows, custom_columns_now)
    # Notes/flags change far more often than custom columns (edited
    # ad hoc throughout the day, not just occasionally) -- re-apply live on
    # every run, same reasoning as custom columns above, so a note/flag you
    # just saved shows up immediately even when serving from this morning's
    # snapshot instead of waiting for the next refresh.
    apply_notes_to_rows(_market_rows, ticker_notes_now, min_vstop_weeks=settings_now.get("tech_uptrend_min_vstop_weeks", 3),
                        expert_views=expert_views_now_global, fundamentals=fundamentals_now_global)
    # Interested / Sentiment / Expert Take / Expert News? -- re-applied live
    # every run (like notes above) from the files already loaded once here.
    # Resolved in this loop, before any tab or the sidebar renders, so they are
    # filterable and sortable (AGENTS.md's row-dict contract), and via the SAME
    # function fetch_all_markets uses, so the nightly alert job evaluates them
    # identically -- see stock_data.apply_view_fields_to_rows.
    apply_view_fields_to_rows(_market_rows, fundamentals_now_global, expert_views_now_global, interested_now,
                              stage_analysis_now, scan_groups=settings_now.get("scan_groups"))
    # The age behind the "haven't updated in 3+ days" caption is stored at
    # fetch time; recomputed here so it keeps counting when the refresh stops.
    refresh_data_end_age(_market_rows)

# A late Stage Analysis upload (owner, 2026-10-31): Expert Take is Stage-led, and a
# missed week changes nothing on screen by itself, so it is flagged in red at the top
# of the page, above the tabs (the 9 PM ET alerts job posts the same text to Discord).
_stage_late = stage_late_notice(stage_upload_status(
    stage_analysis_now, [r.get("ticker") for _rows in per_market.values() for r in _rows]))
if _stage_late:
    st.error(_stage_late, icon="🔴")

# Read from the snapshot already parsed above when there is one; the served
# and live-fetch paths fall back to the file. Only used for the per-tab
# "too little history" caption.
try:
    short_history_now = (snapshot or load_data_snapshot() or {}).get("short_history") or {}
except Exception:
    short_history_now = {}

source_label = "daily snapshot" if using_snapshot else "live fetch"
st.sidebar.caption(f"Data as of: {as_of} ({source_label})" if as_of else "Data as of: no data yet")
# Age of the snapshot, spelled out. The caption above has always shown the
# timestamp, but a date three days old reads much like a fresh one at a glance
# -- which is how a frozen container went unnoticed for three days. An explicit
# age, and a warning past SNAPSHOT_STALE_WARN_HOURS, does not.
_snap_age_h = snapshot_age_hours(as_of)
if _snap_age_h is not None:
    _now_utc = datetime.now(timezone.utc)
    _scheduled_h = refresh_hours_since(snapshot_stamp(as_of), _now_utc)
    if _scheduled_h >= SNAPSHOT_STALE_WARN_HOURS:
        st.sidebar.warning(
            f"⚠️ Snapshot is {_snap_age_h:.0f}h old, {_scheduled_h:.0f}h of it inside the refresh "
            "schedule (Sun 10 PM – Fri 5 PM ET, every 30 min). The scheduled refresh may have stopped, "
            "or this app may be serving a stale checkout -- try Refresh Data, "
            "or reboot the app from Streamlit Cloud."
        )
    else:
        _paused = "" if in_refresh_window(_now_utc) else " · refresh paused (outside the schedule)"
        st.sidebar.caption(f"↻ {_snap_age_h:.1f}h old · sync: {_pull_note}{_paused}")
# Set by the end-of-run push below when it failed; that push retries on every
# run, so this clears itself once GitHub accepts the files.
# A push that met a newer copy in the data repo merged the two (github_sync.push_all_config); say so for a
# while, since a list on screen may predate the other side's changes until the page is reloaded.
_merge_note = recent_merge_note()
if _merge_note:
    st.sidebar.info(f"🔀 {_merge_note} Reload the page if a list looks out of date.")
if st.session_state.get("_config_push_error"):
    _failed_files, _failed_msg = st.session_state["_config_push_error"]
    st.sidebar.warning(
        f"Not yet saved to GitHub: {', '.join(_failed_files)} ({_failed_msg}). "
        "Retried on your next click -- or use **Push config to GitHub** in the Alert Rules tab."
    )
markets_registry_now = load_markets_registry()
st.sidebar.caption(
    " · ".join(
        f"{markets_registry_now.get(mkt, {}).get('label', mkt)}: {len(per_market.get(mkt, []))}"
        for mkt in markets_registry_now.keys()
    )
)

market_keys_now = list(markets_registry_now.keys())
market_tab_labels = [markets_registry_now[mkt]["label"] for mkt in market_keys_now]

# Two combined views, sequenced AFTER the real watchlists: "All Invested"
# and "All Watchlist" -- roll-ups read as a summary of the tabs before them.
# Synthetic keys ("all_invested"/"all_watchlist") namespace their own widget
# state -- see render_market_tab's combined_markets docstring -- and are
# reserved in stock_data.add_watchlist (via DEFAULT_WATCHLIST_GROUPS), so a
# watchlist labelled "All Invested" cannot mint the same key and collide on
# every per-market widget. The KEY and LABEL of each group are fixed here (no UI to
# create a 3rd/4th group, by design) -- only MEMBERSHIP is user-editable,
# via the "Configure this view" expander rendered on each combined tab,
# which reads/writes watchlist_groups.json through load_watchlist_groups().
# From watchlist_labels, so the labels a watchlist may not take
# (watchlist_label_error) and the labels the tab strip shows are one list.
COMBINED_TAB_DEFS = list(COMBINED_TAB_LABELS.items())
combined_keys = [k for k, _ in COMBINED_TAB_DEFS]
combined_tab_labels = [lbl for _, lbl in COMBINED_TAB_DEFS]
combined_display_label_by_key = {k: lbl for k, lbl in COMBINED_TAB_DEFS}
watchlist_groups_now = load_watchlist_groups()
combined_markets_by_key = {k: watchlist_groups_now.get(k, []) for k in combined_keys}

# key= + on_change="rerun" is what makes the tab strip TRACK its selection.
# Without them st.tabs re-selects its first tab on every script run, so any
# st.rerun() -- and the Alert Rules tab fires one on nearly every interaction
# -- dumped you back on the first watchlist. The rule expander underneath was
# still open (it keeps its own state); you just weren't on that tab any more,
# which reads exactly like the alert collapsing.
#
# This block is instantiated as early as possible in the script -- BEFORE
# render_shared_column_picker() and the dashboard shortcut controls below,
# both of which have widgets (e.g. "Show fundamental columns") that call
# st.rerun() immediately on change. A keyed widget's session_state entry is
# only kept alive across a rerun if that widget is actually re-instantiated
# during the run that precedes it; an st.rerun() fired from code positioned
# BEFORE this point used to cut the script short before st.tabs() was ever
# reached on that pass, silently orphaning "main_tabs" and dumping the user
# back on the first tab (confirmed empirically -- session_state["main_tabs"]
# read back as None immediately after such a rerun). Instantiating the tab
# strip first closes that gap for every widget below it, not just one.
#
# Tab bodies still all execute: with on_change="rerun" they run unless each is
# individually guarded on `.open`. The market tabs are not guarded, but not
# because another tab reads their results (none does -- alert_matches and the
# rest are locals of render_market_tab): a widget that isn't rendered loses its
# session_state, so gating them would reset each tab's filters, search and
# unsaved watchlist edits whenever you switched away. The News tab IS guarded,
# with its few widget keys kept alive by hand (see `with tab_news:`).
# Real watchlists first (in markets.json order -- the registry's insertion
# order IS the display order), then the combined roll-ups, then the two fixed
# tabs. Reorder watchlists by reordering markets.json, not by hardcoding a
# list here: a watchlist added later appends to the registry and picks up its
# tab automatically.
# The dashboard controls ("Show fundamental columns", "Add Watchlist") are drawn
# ABOVE the tab strip, but their widgets must still be created AFTER it (they
# rerun on change, see above). A container made here holds their place; they are
# filled in further down. Until 2026-11-22 they were created after st.tabs in the
# main area, so they landed below every tab's content, at the bottom of the page.
_dash_slot = st.container()
all_tabs = st.tabs(market_tab_labels + combined_tab_labels + ["News", "Alert Rules"],
                   key="main_tabs", on_change="rerun")
# The watchlist tabs skip the work for a tab that is not on screen, on a phone
# and on desktop alike (the `hidden` argument of render_market_tab, and
# render_expert_view_expander). The News tab reads the User-Agent itself.
n_markets = len(market_keys_now)
market_tabs = dict(zip(market_keys_now, all_tabs[:n_markets]))
combined_tabs = dict(zip(combined_keys, all_tabs[n_markets:-2]))
tab_news, tab_alerts = all_tabs[-2], all_tabs[-1]

# Which tab is on screen, so the sidebar sort control can edit THAT tab's
# order. st.tabs(key=...) stores the selected tab's LABEL, defaulting to the
# first tab's label on the very first render. Market tabs are inserted before
# the two fixed tabs, so a watchlist labelled "News" or "Alert Rules" wins the
# name and keeps its sort control (those two have no table to sort anyway).
_tab_label_to_market = {"News": None, "Alert Rules": None}
_tab_label_to_market.update(dict(zip(combined_tab_labels, combined_keys)))
_tab_label_to_market.update(dict(zip(market_tab_labels, market_keys_now)))
_active_label = st.session_state.get("main_tabs") or (market_tab_labels + combined_tab_labels)[0]
_active_market = _tab_label_to_market.get(_active_label)

# Field types don't vary by market, so a slice of whatever rows exist is
# enough to tell the sort control whether a column is numeric, text or a date.
_sample_rows = [r for rows in per_market.values() for r in rows[:5]]
# Every OTHER sortable tab, as (label, market_key) -- the source list for
# "Copy sort from". News/Alert Rules map to None and are excluded.
_other_tabs = [(lbl, mkt) for lbl, mkt in _tab_label_to_market.items()
               if mkt and mkt != _active_market]
shared_visible_keys, shared_label_by_key, shared_key_by_label = render_shared_column_picker(
    ema_col_labels(settings_now),
    active_market=_active_market,
    active_market_label=_active_label if _active_market else None,
    sample_rows=_sample_rows,
    other_tabs=_other_tabs,
)
st.sidebar.caption(DISCLAIMER)

# Prominent, upfront dashboard controls -- shortcuts to settings that
# otherwise require opening a sidebar expander or the Settings dialog.
# These read/write the exact same settings.json / markets.json as those
# other locations, so all access points always stay in sync.
with _dash_slot, _Contained("The dashboard controls"):
    _show_flash("dashboard")
    dash1, dash2 = st.columns([1, 3])
    with dash1:
        dash_show_fundamentals = st.checkbox(
            "Show fundamental columns",
            value=settings_now.get("show_fundamental_columns", True),
            key="dash_show_fundamental_columns_toggle",
            help="Sentiment, Qtr Profit/Revenue Growth %. Same setting as the toggle in the column picker.",
        )
        if dash_show_fundamentals != settings_now.get("show_fundamental_columns", True):
            _set_show_fundamentals(dash_show_fundamentals)
    with dash2:
        with st.popover("➕ Add Watchlist"):
            dash_wl_label = st.text_input("Label", key="dash_new_watchlist_label", placeholder="e.g. UK Watchlist")
            dash_wl_bench = st.text_input("Fallback benchmark", key="dash_new_watchlist_bench", placeholder="e.g. ^FTSE",
                                          help="Used only for a ticker whose index can't be detected. Every US or India ticker is measured against its own index (S&P 500 → SPY, Nifty 500 → ^CRSLDX), whatever this says.")
            if st.button("Add", key="dash_add_watchlist_btn"):
                if not dash_wl_label.strip() or not dash_wl_bench.strip():
                    st.error("Both a label and a fallback benchmark are required.")
                elif watchlist_label_error(dash_wl_label, load_markets_registry()):
                    st.error(watchlist_label_error(dash_wl_label, load_markets_registry()))
                else:
                    from stock_data import add_watchlist as _dash_add_watchlist
                    _dash_add_watchlist(dash_wl_label.strip(), dash_wl_bench.strip())
                    gh_token, gh_repo, gh_branch = get_data_repo_config(getattr(st, "secrets", None))
                    if gh_token and gh_repo:
                        with st.spinner("Pushing new watchlist to GitHub..."):
                            ok, msg = push_all_config(gh_token, gh_repo, gh_branch, filenames=["markets.json", "watchlist.json", "custom_filters.json"], message=f"Add watchlist {dash_wl_label.strip()}")
                            if not ok:
                                _queue_flash("dashboard", "error", f"Failed to push to GitHub: {msg}")
                    _queue_flash("dashboard", "success", f"Added \"{dash_wl_label.strip()}\".")
                    st.rerun()

for ck in combined_keys:
    # Contained (see _Contained): one tab that raises shows an error in that tab,
    # and every other tab, Alert Rules and the end-of-run config push still run.
    with combined_tabs[ck], _Contained(f"The {combined_display_label_by_key[ck]} tab"):
        combined_markets_here = combined_markets_by_key[ck]
        # De-duplicated by ticker, first member wins. A ticker can sit in more
        # than one member watchlist (one was in both US Watchlist and another
        # member), and a raw concatenation rendered it
        # twice -- which crashed the tab outright, because the per-ticker
        # widgets downstream are keyed on {market}_{ticker} and the second copy
        # collided (StreamlitDuplicateElementKey on re_ev_all_watchlist_<ticker>).
        # Which copy survives doesn't change any displayed number: the rows are
        # identical apart from their `market` tag, since every metric including
        # Mansfield RS is computed against the ticker's own index (see
        # ticker_index.json), not the member watchlist's benchmark.
        seen_tickers = set()
        combined_results = []
        for m in combined_markets_here:
            for r in per_market.get(m, []):
                if r["ticker"] in seen_tickers:
                    continue
                seen_tickers.add(r["ticker"])
                combined_results.append(r)
        render_market_tab(
            ck, combined_results, settings_now, shared_visible_keys, shared_label_by_key,
            saved_sort_levels(ck, shared_key_by_label), combined_markets=combined_markets_here,
            combined_label=combined_display_label_by_key[ck], short_history=short_history_now,
            hidden=not combined_tabs[ck].open,
        )

for mkt in market_keys_now:
    with market_tabs[mkt], _Contained(f"The {markets_registry_now[mkt]['label']} tab"):
        render_market_tab(
            mkt, per_market.get(mkt, []), settings_now, shared_visible_keys, shared_label_by_key,
            saved_sort_levels(mkt, shared_key_by_label), short_history=short_history_now,
            hidden=not market_tabs[mkt].open,
        )

with tab_news, _Contained("The News tab"):
    # Only on the run where the News tab is on screen. Every tab body runs on
    # every rerun, and this one is the heaviest that nothing else reads: breadth
    # and performance charts plus the news digest, ~540 lines of plotly work
    # paid on every click anywhere in the app. Like every tab, nothing outside
    # it reads what it computes, so skipping it changes nothing on the visible tab.
    # main_tabs reruns on change, so opening News renders it on that same click.
    if not tab_news.open:
        # A widget that is not rendered on a run loses its session_state, so
        # these would reset every time you left the tab. Re-assigning keeps them.
        for _k in ("time_horizon_filter", "breadth_us_index", "breadth_show_50d", "news_scope_select",
                   "breadth_watchlist_left", "breadth_watchlist_right", "results_growth_basis", "results_fields",
                   "results_quarters",
                   *[k for k in st.session_state if str(k).startswith("breadth_benchmark_")]):
            if _k in st.session_state:
                st.session_state[_k] = st.session_state[_k]
    else:
        st.subheader("Market Breadth & Performance")
        col_filter, col_refresh = st.columns([3, 1])
        with col_filter:
            # 6 Months and 1 Year added 2026-10-14: at 3 years the last few days
            # share about a pixel, so the line looked as if it stopped days early.
            # 1.5 and 3 Years added and the list made a dropdown, 1.5 Years the
            # default (owner, 2026-10-15).
            _horizon_months = {"6 Months": 6, "1 Year": 12, "1.5 Years": 18, "2 Years": 24,
                               "3 Years": 36, "5 Years": 60}
            # A saved choice that no longer exists falls back to the default.
            if st.session_state.get("time_horizon_filter") not in (None, *_horizon_months):
                del st.session_state["time_horizon_filter"]
            time_filter = st.selectbox("Time Horizon", list(_horizon_months), index=2,
                                       key="time_horizon_filter")
            months = _horizon_months.get(time_filter, 18)
            # The right-hand column's index (2026-10-15: S&P 500 or Nasdaq 100; a
            # dropdown of every index_registry index but the left's Nifty 500 since
            # 2026-10-28, S&P 500 the default -- owner). Its breadth, highs/lows and
            # return curve all follow this; the return curve is the invested
            # watchlist of the index's own market (India Invested against an
            # Indian index), so it always compares like with like. The key keeps
            # its 2026-10-15 name: a choice made before the change still holds.
            # US first (the right column was the US one), then the Nifty indexes, large to small cap.
            _right_indexes = {ix["label"]: ix for ix in sorted(index_registry.INDEXES, key=lambda ix: ix["region"] != "US")
                              if ix["key"] != "INDIA"}
            if st.session_state.get("breadth_us_index") not in (None, *_right_indexes):
                del st.session_state["breadth_us_index"]
            right_index_label = st.selectbox("Right-hand index", list(_right_indexes),
                                             index=list(_right_indexes).index("S&P 500"), key="breadth_us_index")
            _right_ix = _right_indexes.get(right_index_label) or index_registry.BY_KEY["US"]
            right_breadth_key, right_bench_ticker = _right_ix["key"], _right_ix["benchmark"]
            right_watchlist_key = "india_invested" if _right_ix["region"] == "INDIA" else "us_invested"
            # A second line on every breadth chart (2026-10-15): % above the 50-day
            # SMA, the shorter-term read, in amber under the 200-day's green. On by
            # default (owner, 2026-10-15).
            show_50 = st.toggle("Show % above 50-day SMA", value=True, key="breadth_show_50d")
            # The quarterly results rows (2026-10-28): growth on the same quarter a
            # year earlier (YoY, the default -- owner) or the quarter before (QoQ),
            # for both rows. Deselecting the pill reads as YoY.
            results_basis = st.segmented_control("Quarterly results growth", ["YoY", "QoQ"], default="YoY",
                                                 key="results_growth_basis") or "YoY"
            # Which of the four fields the rows draw (owner, 2026-10-28: all four
            # by default, each one can be hidden).
            results_fields = st.pills("Quarterly results fields", list(quarterly_results.FIELDS),
                                      selection_mode="multi", default=list(quarterly_results.FIELDS),
                                      format_func=quarterly_results.FIELD_LABELS.get, key="results_fields") or []
            # How many quarters the rows show (2026-10-29): the job keeps three
            # years of quarters, so YoY builds to two years (8 bars), the default.
            results_quarters = st.selectbox("Quarters shown", [4, 6, 8], index=2, key="results_quarters")
        
        with col_refresh:
            # Starts the market-breadth workflow (2026-10-15): breadth, the
            # performance curves AND data_snapshot.json, so the watchlist tabs come
            # back as current as the charts. It used to only clear the cache and
            # rerun, which re-read the same files -- nothing was fetched. No rerun
            # here: it would wipe the message. The app re-pulls the files every 5
            # minutes, so the new data appears on its own once the run commits.
            if st.button("🔄 Refresh Charts", width="stretch", key="breadth_refresh_charts"):
                token, repo, _ = get_github_config(st.secrets)
                if token and repo:
                    ok, msg = trigger_github_workflow(token, repo, "market-breadth.yml")
                    if ok:
                        st.success(f"Refresh started: breadth, performance and watchlist prices. "
                                   f"[View it on GitHub](https://github.com/{repo}/actions/workflows/market-breadth.yml) "
                                   "-- about 10 minutes, then the charts update within 5.")
                    else:
                        st.error(f"Failed to start refresh: {msg}")
                else:
                    st.error("Missing GITHUB_TOKEN or GITHUB_REPO in secrets.")

        # Helpers
        import plotly.graph_objects as go
        import pandas as pd

        def plot_performance_plotly(df, portfolio_name, benchmark_name):
            if df is None or df.empty:
                return
            fig = go.Figure()
            fig.add_trace(go.Scatter(x=df.index, y=df['Portfolio'], name=portfolio_name, line=dict(color='#3498db', width=2)))
            fig.add_trace(go.Scatter(x=df.index, y=df['Benchmark'], name=benchmark_name, line=dict(color='#95a5a6', width=1.5, dash='dot')))
            fig.update_layout(
                height=250, margin=dict(l=0, r=0, t=10, b=0),
                hovermode="x unified",
                xaxis=dict(showspikes=True, spikemode="across", spikesnap="cursor", showline=True, showgrid=False),
                yaxis=dict(showgrid=True, title="Return (Base 100)"),
                legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1)
            )
            st.plotly_chart(fig, width="stretch")

        def plot_breadth_plotly(df, title, y_label, show_50=False):
            if df is None or df.empty:
                return
            fig = go.Figure()
            colors = ['#2ecc71', '#e74c3c', '#f39c12']
            for i, col in enumerate([c for c in df.columns if c != 'Date']):
                fig.add_trace(go.Scatter(x=df['Date'], y=df[col], name=col, line=dict(color=colors[i % len(colors)], width=1.5)))
            
            if show_50:
                fig.add_hline(y=50, line_dash="dash", line_color="rgba(0,0,0,0.3)", annotation_text="50%")
            
            fig.update_layout(
                height=250, margin=dict(l=0, r=0, t=10, b=0),
                hovermode="x unified",
                xaxis=dict(showspikes=True, spikemode="across", spikesnap="cursor", showline=True, showgrid=False),
                yaxis=dict(showgrid=True, title=y_label, range=[0, 100] if show_50 else None),
                legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1) if len(df.columns) > 2 else dict(visible=False)
            )
            st.plotly_chart(fig, width="stretch")

        def calculate_portfolio_returns(closes, tickers, benchmark_ticker, weights=None, filter_months=36):
            if closes is None or closes.empty: return None
            if closes.index.tzinfo is not None:
                cutoff = pd.Timestamp.now(tz=closes.index.tz) - pd.DateOffset(months=filter_months)
            else:
                cutoff = pd.Timestamp.now().normalize() - pd.DateOffset(months=filter_months)
            
            closes = closes[closes.index >= cutoff]
            if closes.empty: return None
        
            valid_tickers = [t for t in tickers if t in closes.columns]
            if not valid_tickers: return None
        
            # Fill interior gaps before taking returns. pandas 3 dropped
            # pct_change's implicit forward-fill, so a ticker missing one day
            # (yfinance calendars differ per stock) got a NaN return on the NEXT
            # day too and its whole move across the gap vanished -- India Invested
            # lost 44 returns and its 5Y curve read 686 instead of 697. The
            # .where(bfill) mask keeps the fill inside each ticker's own history,
            # so a late listing or a delisting isn't padded with fake 0% days.
            raw = closes[valid_tickers]
            filled = raw.ffill().where(raw.bfill().notna())
            returns = filled.pct_change(fill_method=None)
        
            w_dict = {}
            for t in valid_tickers:
                w_dict[t] = weights.get(t, 1.0) if weights else 1.0
            w_series = pd.Series(w_dict)
        
            valid_weights = returns.notna() * w_series
            weighted_returns = (returns * valid_weights).sum(axis=1) / valid_weights.sum(axis=1)
        
            portfolio = 100 * (1 + weighted_returns).cumprod()
            portfolio.iloc[0] = 100
            
            bench = None
            if benchmark_ticker in closes.columns and closes[benchmark_ticker].first_valid_index() is not None:
                first_val = closes[benchmark_ticker].bfill().iloc[0]
                if first_val > 0:
                    bench = (closes[benchmark_ticker] / first_val) * 100
                
            if portfolio is not None and bench is not None:
                return pd.DataFrame({"Portfolio": portfolio, "Benchmark": bench})
            return None

        def format_json_breadth(market_data, filter_months):
            """(% above the SMAs, 52-week highs / lows, drawdown) DataFrames for a
            market_breadth.json block, from `filter_months` back."""
            if not market_data: return None, None, None
            cutoff = pd.Timestamp.now().normalize() - pd.DateOffset(months=filter_months)
        
            # SMA
            hist = market_data.get("history", {})
            df_ema = pd.DataFrame(list(hist.items()), columns=["Date", "% Above 200d SMA"]) if hist else pd.DataFrame()
            if not df_ema.empty:
                # The 50-day series, on the same days; absent from a block stored
                # before 2026-10-15 (the column is then all NaN and not drawn).
                df_ema["% Above 50d SMA"] = df_ema["Date"].map(market_data.get("history_50") or {})
                df_ema["Date"] = pd.to_datetime(df_ema["Date"])
                df_ema = df_ema[df_ema["Date"] >= cutoff]
            
            # HL
            h_hist = market_data.get("highs_history", {})
            l_hist = market_data.get("lows_history", {})
            df_hl = pd.DataFrame()
            if h_hist and l_hist:
                df_hl = pd.DataFrame({
                    "Date": pd.to_datetime(list(h_hist.keys())),
                    "% New Highs": list(h_hist.values()),
                    "% New Lows": list(l_hist.values())
                })
                df_hl = df_hl[df_hl["Date"] >= cutoff]

            # Drawdown from the 52-week high (2026-10-30); empty for a block
            # stored before then, until the next breadth run redoes it.
            df_dd = breadth_charts.drawdown_frame(market_data.get("drawdown_history"), cutoff)

            return df_ema, df_hl, df_dd

        # Load Data
        breadth_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "market_breadth.json")
        breadth_data = {}
        # Guarded like the two loads below (2026-11-22): a torn or truncated file
        # (a crash mid-write, a bad pull) raised here and took down the whole News
        # tab. Regenerable data, so an unreadable file reads as empty and every
        # breadth panel says why (_stale_suffix) until the next breadth run.
        _breadth_unreadable = False
        if os.path.exists(breadth_file):
            try:
                with open(breadth_file) as f:
                    breadth_data = json.load(f)
                if not isinstance(breadth_data, dict):
                    raise ValueError("not a JSON object")
            except (OSError, ValueError) as _be:
                print(f"[news] market_breadth.json unreadable: {_be}")
                breadth_data = {}
                _breadth_unreadable = True
                st.warning("The market breadth file (market_breadth.json) could not be read, so the breadth "
                           "charts are empty. The next market-breadth run rewrites it.")

        # Dashboard portfolio-vs-benchmark curves come from dashboard_perf.json,
        # built by the same GitHub Actions market-breadth workflow -- NO live
        # yfinance at render. Each market stores {ticker: {date: close}}, and the
        # benchmark ticker is included as its own column so calculate_portfolio_returns
        # works exactly as when the data was fetched live.
        perf_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard_perf.json")
        perf_data = {}
        perf_as_of = None
        if os.path.exists(perf_file):
            try:
                with open(perf_file) as f:
                    perf_data = json.load(f)
                perf_as_of = perf_data.get("as_of")
            except Exception:
                perf_data = {}

        # Quarterly results (2026-10-28), from quarterly_results.json -- built by
        # quarterly-results.yml, no live fetch. Regenerable data: a missing or
        # torn file just means the rows say there is nothing yet.
        results_data = {}
        try:
            with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   quarterly_results.QUARTERLY_RESULTS_FILE)) as f:
                results_data = json.load(f)
            if not isinstance(results_data, dict):
                results_data = {}
        except (OSError, ValueError):
            results_data = {}
        _results_tickers = results_data.get("tickers") or {}
        _results_members = results_data.get("members") or {}
        _results_cache = {}

        def _results_rows(tickers):
            """(quarters, companies with stored results) for a group, under the toggle's basis."""
            key = (results_basis, results_quarters, tuple(tickers))
            if key not in _results_cache:
                _results_cache[key] = quarterly_results.summarize(_results_tickers, tickers,
                                                                  basis=results_basis.lower(),
                                                                  quarters=results_quarters)
            return _results_cache[key]

        # Short names for a title's latest-quarter figures, in field order.
        _results_short = {"rev": "Rev", "ni": "Profit", "eps": "EPS", "margin": "OPM"}

        def _results_title(name, rows, total):
            if not rows:
                return f"{name}: Quarterly Results ({results_basis}, median company)"
            r = rows[-1]

            def fmt(key):
                v = r[key]
                if v is None:
                    return "--"
                return f"{v:.1f}%" if key == "margin" else f"{v:+.1f}%"
            figures = ", ".join(f"{_results_short[k]} {fmt(k)}" for k in quarterly_results.FIELDS
                                if k in results_fields)
            # Two lines: one line ran past a half-width panel and was clipped.
            return (f"{name}: Quarterly Results ({results_basis}, median)<br>{r['label']}"
                    + (f": {figures}" if figures else "") + f"; {r['reported']} of {total} reported")

        def _results_empty(name, companies, tickers):
            if not results_fields:
                return "Pick a field to show above (Revenue growth, Profit growth, EPS growth, OPM)"
            if not results_data:
                return "No quarterly results yet - stored by the first quarterly-results run"
            if not companies:
                return f"No stored results for {name}'s stocks yet"
            # Quarters exist, but every figure came from too few companies.
            if quarterly_results.summarize(_results_tickers, tickers, basis=results_basis.lower(),
                                           min_companies=1, min_share=0)[0]:
                return (f"Too few companies per figure - each needs {quarterly_results.MIN_COMPANIES}+ "
                        f"with both quarters stored")
            if results_basis == "YoY":
                return "No YoY quarter yet - one fills in each results season as quarters are stored"
            return "Not enough quarters stored yet"

        def render_results_row(panels, chart_key):
            """The fourth row: one quarterly results panel per (name, tickers,
            compare tickers or None, compare name) -- side by side, or stacked on a phone."""
            n = len(panels)
            built = []
            for name, tickers, cmp_tickers, cmp_name in panels:
                rows, companies = _results_rows(tickers)
                cmp_rows = _results_rows(cmp_tickers)[0] if cmp_tickers else None
                built.append((name, rows, companies, len(dict.fromkeys(tickers)), cmp_rows, cmp_name, tickers))
            titles = [_results_title(nm, rows, tot) for nm, rows, _, tot, _, _, _ in built]
            if _mobile:
                fig_r = make_subplots(rows=n, cols=1, vertical_spacing=0.18,
                                      specs=[[{"secondary_y": True}] for _ in range(n)],
                                      subplot_titles=titles)
                pos = [(i + 1, 1) for i in range(n)]
            else:
                fig_r = make_subplots(rows=1, cols=n, horizontal_spacing=0.07,
                                      specs=[[{"secondary_y": True} for _ in range(n)]],
                                      subplot_titles=titles)
                pos = [(1, i + 1) for i in range(n)]
            legend_drawn = False
            for (name, rows, companies, total, cmp_rows, cmp_name, tickers), (rr, cc) in zip(built, pos):
                if rows and results_fields:
                    breadth_charts.add_results(fig_r, rows, rr, cc, results_basis, compare=cmp_rows,
                                               compare_name=cmp_name, legend=not legend_drawn,
                                               show=results_fields)
                    legend_drawn = True
                else:
                    breadth_charts.no_data(fig_r, rr, cc, _results_empty(name, companies, tickers))
            breadth_charts.style_results(fig_r, height=(380 * n) if _mobile else 380, mobile=_mobile)
            st.plotly_chart(fig_r, width="stretch", key=chart_key, config=breadth_charts.plotly_config(_mobile))

        def _closes_from_perf(market):
            series_map = perf_data.get("markets", {}).get(market, {})
            if not series_map:
                return None
            df = pd.DataFrame({t: dict(s) for t, s in series_map.items()})
            df.index = pd.to_datetime(df.index)
            return df.sort_index()
            
        # Each curve is the whole watchlist, equal-weighted, against its own
        # benchmark: India Invested vs Nifty 500 (^CRSLDX), US Invested vs SPY.
        # The India side used to be filtered down to whichever of its tickers were
        # flagged in invested.json and weighted by that file; both are gone with
        # the flag (every stored weight was 1.0, i.e. equal-weight already, and the
        # filter matched all 29 tickers -- so the curves are unchanged).
        #
        # These are the "US Invested"/"India Invested" WATCHLISTS keyed by their
        # markets.json registry keys -- not to be confused with market_breadth.json's
        # "US"/"INDIA" keys below, which represent national S&P 500/Nifty 500
        # breadth and are unrelated to the watchlist registry (see that lookup's
        # own comment).
        right_tickers = watchlists_now.get(right_watchlist_key, [])
        ind_tickers = watchlists_now.get("india_invested", [])

        st.divider()

        from plotly.subplots import make_subplots

        # We will build a single 3x2 subplot figure so hover spikes sync perfectly across all rows.
        with st.spinner("Loading Dashboards..."):
            closes_ind = None
            df_perf_ind = None
            if ind_tickers:
                closes_ind = _closes_from_perf("india_invested")
                if closes_ind is not None and "^CRSLDX" in closes_ind.columns:
                    df_perf_ind = calculate_portfolio_returns(closes_ind, ind_tickers, "^CRSLDX", weights=None, filter_months=months)
            
            closes_right = None
            df_perf_right = None
            if right_tickers:
                closes_right = _closes_from_perf(right_watchlist_key)
                # The block stores the market's own benchmark (SPY, ^CRSLDX); another
                # index comes from dashboard_perf.json's "benchmarks" (QQQ for Nasdaq
                # 100, ^NSEI for Nifty 50, ...).
                if closes_right is not None and right_bench_ticker not in closes_right.columns:
                    _bench_series = (perf_data.get("benchmarks") or {}).get(right_bench_ticker)
                    if _bench_series:
                        _b = pd.Series(_bench_series, dtype=float, name=right_bench_ticker)
                        _b.index = pd.to_datetime(_b.index)
                        closes_right = closes_right.join(_b, how="outer")
                if closes_right is not None and right_bench_ticker in closes_right.columns:
                    df_perf_right = calculate_portfolio_returns(closes_right, right_tickers, right_bench_ticker, weights=None, filter_months=months)
            
            if perf_as_of:
                st.caption(
                    f"Portfolio & breadth data as of {perf_as_of} — refreshed by the scheduled GitHub Action. "
                    "Watchlist curves are the CURRENT watchlist, equal-weighted and rebalanced daily, "
                    "price return (no dividends) — a hindsight view, not your realized P&L. Breadth history "
                    "uses TODAY's index members, so earlier years read somewhat stronger than they were "
                    "(survivorship bias)."
                )

            # The market read (owner, 2026-10-31): a few sentences per index on what its
            # charts say, written twice a day by market-read.yml into market_read.json.
            # Open when the tab loads (owner, 2026-10-31), with an (i) button per column
            # that folds it away; an open box pushes the charts down. Plain session keys
            # (not widget state) hold what the viewer changed, so it survives reruns and a
            # trip to another tab.
            _read_data = market_read.load_market_read()

            def _flip_market_read(state_key, default=False):
                st.session_state[state_key] = not st.session_state.get(state_key, default)

            _read_cols = st.columns(2)
            for _rcol, _rkey, _rlabel, _rstate in (
                    (_read_cols[0], "INDIA", "Nifty 500", "market_read_open_ind"),
                    (_read_cols[1], right_breadth_key, right_index_label, "market_read_open_right")):
                with _rcol:
                    if _rkey not in market_read.READ_INDEX_KEYS:
                        st.caption("Reads are written for Nifty 500 and the S&P 500 only.")
                        continue
                    st.button(f"ⓘ {_rlabel} read", key=f"{_rstate}_button", on_click=_flip_market_read,
                              args=(_rstate, True),
                              help="What this index's charts say, written after each market's close "
                                   "(Nifty 6:30 AM ET, US 5:30 PM ET).")
                    if st.session_state.get(_rstate, True):
                        with st.container(border=True):
                            _rix = index_registry.BY_KEY.get(_rkey) or {}
                            st.markdown(market_read.box_markdown(
                                market_read.latest_entry(_read_data, _rkey), _rlabel,
                                "6:30 AM ET" if _rix.get("region") == "INDIA" else "5:30 PM ET"))

            # market_breadth.json's "INDIA"/"US" keys are fixed national-index
            # breadth (Nifty 500 / S&P 500), independent of the watchlist
            # registry -- NOT renamed alongside markets.json/watchlist.json, so
            # these stay as the literal keys refresh_market_breadth.py writes.
            df_ema_ind, df_hl_ind, df_dd_ind = format_json_breadth(breadth_data.get("markets", {}).get("INDIA"), months)
            df_ema_right, df_hl_right, df_dd_right = format_json_breadth(
                breadth_data.get("markets", {}).get(right_breadth_key), months)

            # A phone or tablet, from the request's User-Agent (no header -> desktop).
            try:
                _mobile = breadth_charts.is_mobile(st.context.headers.get("User-Agent", ""))
            except Exception:
                _mobile = False

            def get_val(df, col):
                if df is not None and not df.empty and col in df.columns and pd.notna(df[col].iloc[-1]):
                    return f"{df[col].iloc[-1]:.1f}"
                return "--"

            # ", 50d: 45.2%" in a breadth title while the 50-day line is shown.
            def _fifty(df):
                return f", 50d: {get_val(df, '% Above 50d SMA')}%" if show_50 else ""

            # The latest day, named in each title. 3 years at under a pixel per
            # day put the last three days within ~2 px of the edge, so the hover
            # snapped to Oct 7 and Oct 9's data looked missing (2026-10-09).
            def get_last_date(df):
                if df is not None and not df.empty and "Date" in df.columns:
                    d = df["Date"].max()
                    return f"{d:%b} {d.day}"
                return "--"
            
            # `or {}` is load-bearing: refresh_market_breadth.py's calculate_breadth
            # returns None when every download batch fails, and a stored None made
            # .get("US", {}) return None -- .get("total") on it raised AttributeError
            # and took down this whole tab, not just one chart. The refresh script no
            # longer writes None, but an older snapshot may still carry one.
            def _breadth_block(market_key):
                return (breadth_data.get("markets") or {}).get(market_key) or {}

            # A market whose own as_of differs from the file's is preserved data from
            # an earlier run -- its leg failed and main() kept the previous block
            # rather than wiping it. Label it instead of passing it off as current.
            _breadth_as_of = breadth_data.get("as_of")

            def _stale_suffix(market_key):
                if _breadth_unreadable:
                    return " [breadth file unreadable]"
                block_as_of = _breadth_block(market_key).get("as_of")
                if block_as_of and _breadth_as_of and block_as_of != _breadth_as_of:
                    return f" [stale: {block_as_of}]"
                return ""

            # A reading built from a still-trading session (refresh_market_breadth
            # keeps today's forming bar and stores the block as live).
            def _when(df, market_key):
                return get_last_date(df) + (" intraday" if _breadth_block(market_key).get("live") else "")

            total_ind = _breadth_block("INDIA").get("total", "--")
            total_right = _breadth_block(right_breadth_key).get("total", "--")
            stale_ind = _stale_suffix("INDIA")
            stale_right = _stale_suffix(right_breadth_key)
            
            title_ema_ind = f"Nifty 500: % Above 200-Day SMA ({_when(df_ema_ind, 'INDIA')}: {get_val(df_ema_ind, '% Above 200d SMA')}%{_fifty(df_ema_ind)}, Captured: {total_ind}){stale_ind}"
            title_ema_right = f"{right_index_label}: % Above 200-Day SMA ({_when(df_ema_right, right_breadth_key)}: {get_val(df_ema_right, '% Above 200d SMA')}%{_fifty(df_ema_right)}, Captured: {total_right}){stale_right}"
        
            title_hl_ind = f"Nifty 500: 52-Week Highs vs Lows ({_when(df_hl_ind, 'INDIA')}: Highs {get_val(df_hl_ind, '% New Highs')}%, Lows {get_val(df_hl_ind, '% New Lows')}%){stale_ind}"
            title_hl_right = f"{right_index_label}: 52-Week Highs vs Lows ({_when(df_hl_right, right_breadth_key)}: Highs {get_val(df_hl_right, '% New Highs')}%, Lows {get_val(df_hl_right, '% New Lows')}%){stale_right}"

            # "≥10% 72.1%, ≥20% 40.3%, ..." -- the latest share at each drawdown level.
            def _down_figures(df):
                return ", ".join(f"≥{lvl}% {get_val(df, f'% Down {lvl}%')}%" for lvl, _ in breadth_charts.DRAWDOWN_SERIES)

            title_dd_ind = f"Nifty 500: % Down From 52-Week High ({_when(df_dd_ind, 'INDIA')}: {_down_figures(df_dd_ind)}){stale_ind}"
            title_dd_right = f"{right_index_label}: % Down From 52-Week High ({_when(df_dd_right, right_breadth_key)}: {_down_figures(df_dd_right)}){stale_right}"
        
            def get_perf(df):
                if df is not None and not df.empty and 'Portfolio' in df.columns and 'Benchmark' in df.columns:
                    # Last VALID value, both sides: the benchmark can have a day the
                    # list does not (a US list against Nifty 500 once India's next
                    # session opens), and that row's portfolio value is NaN -- the
                    # title read "Watchlist: +nan%" (found 2026-10-15).
                    port_valid = df['Portfolio'].dropna()
                    if port_valid.empty:
                        return "--"
                    ret_port = (port_valid.iloc[-1] / 100 - 1) * 100
                    bench_valid = df['Benchmark'].dropna()
                    ret_bench = (bench_valid.iloc[-1] / 100 - 1) * 100 if not bench_valid.empty else float('nan')
                    return f"Watchlist: {ret_port:+.1f}%, Bench: {ret_bench:+.1f}%"
                return "--"
            
            _ind_display_label = markets_registry_now.get("india_invested", {}).get("label", "India Invested")
            _right_display_label = markets_registry_now.get(right_watchlist_key, {}).get(
                "label", "India Invested" if right_watchlist_key == "india_invested" else "US Invested")
            # These used to read markets.json's "benchmark", which holds the TICKER,
            # so the title said "India Invested vs ^CRSLDX". The panels below
            # always plot ^CRSLDX and the chosen right-hand index, so name those directly.
            _ind_bench_label = "Nifty 500"
            _right_bench_label = right_index_label
            title_perf_ind = f"{_ind_display_label} vs {_ind_bench_label} ({get_perf(df_perf_ind)})"
            title_perf_right = f"{_right_display_label} vs {_right_bench_label} ({get_perf(df_perf_right)})"

            # Phones get the eight panels stacked in one column (two side by side
            # are unreadable at that width), titles broken before their figures,
            # and no zoom or drag -- a tap only shows values (2026-10-15).
            # The drawdown row (2026-10-30) sits under the highs / lows: both read
            # the 52-week high.
            _panels = [("ema", "ind", title_ema_ind), ("ema", "right", title_ema_right),
                       ("hl", "ind", title_hl_ind), ("hl", "right", title_hl_right),
                       ("dd", "ind", title_dd_ind), ("dd", "right", title_dd_right),
                       ("perf", "ind", title_perf_ind), ("perf", "right", title_perf_right)]
            if _mobile:
                _panels = [p_ for m in ("ind", "right") for p_ in _panels if p_[1] == m]
                _pos = {(kind, m): (i + 1, 1) for i, (kind, m, _) in enumerate(_panels)}
                fig = make_subplots(rows=8, cols=1, shared_xaxes="all", vertical_spacing=0.04,
                                    subplot_titles=[t.replace(" (", "<br>(", 1) for _, _, t in _panels])
            else:
                _pos = {(kind, m): (i // 2 + 1, i % 2 + 1) for i, (kind, m, _) in enumerate(_panels)}
                # Two lines on desktop too (2026-10-28): with "Nifty Smallcap 250" on
                # the right, one-line titles ran into each other on a narrow window.
                fig = make_subplots(rows=4, cols=2, shared_xaxes="all", vertical_spacing=0.07,
                                    horizontal_spacing=0.05,
                                    subplot_titles=[t.replace(" (", "<br>(", 1) for _, _, t in _panels])

            # An index the job has never stored (Nasdaq 100 until its first run
            # after 2026-10-15, the three Nifty indexes after 2026-10-28) is not a
            # failed refresh -- say so.
            _right_missing_text = (f"No {right_index_label} data yet - stored by the next breadth run"
                                   if not _breadth_block(right_breadth_key) else "No data - last refresh failed")
            # Same for the return panel: the chosen index's prices not stored yet.
            _right_perf_missing_text = (f"No {right_index_label} prices yet - stored by the next breadth run"
                                        if closes_right is not None and right_bench_ticker not in closes_right.columns
                                        else "No data - last refresh failed")

            # An empty panel is indistinguishable from a panel whose data is all
            # zero. Say why it is blank -- the S&P breadth charts sat empty for 8
            # days because a refresh leg was failing silently, and nothing on screen
            # pointed at the refresh job.
            _ind_label = markets_registry_now.get("india_invested", {}).get("label", "India Invested")
            _right_label = _right_display_label
            for _m, _ema, _hl, _dd, _perf, _name, _bench, _missing in (
                    ("ind", df_ema_ind, df_hl_ind, df_dd_ind, df_perf_ind, _ind_label, _ind_bench_label,
                     "No data - last refresh failed"),
                    ("right", df_ema_right, df_hl_right, df_dd_right, df_perf_right, _right_label, _right_bench_label,
                     _right_missing_text)):
                _perf_missing = _right_perf_missing_text if _m == "right" else "No data - last refresh failed"
                _r, _c = _pos[("ema", _m)]
                if _ema is not None and not _ema.empty:
                    breadth_charts.add_breadth(fig, _ema, _r, _c, show_50=show_50)
                else:
                    breadth_charts.no_data(fig, _r, _c, _missing)
                _r, _c = _pos[("hl", _m)]
                if _hl is not None and not _hl.empty:
                    breadth_charts.add_highs_lows(fig, _hl, _r, _c)
                else:
                    breadth_charts.no_data(fig, _r, _c, _missing)
                _r, _c = _pos[("dd", _m)]
                if _dd is not None and not _dd.empty:
                    breadth_charts.add_drawdown(fig, _dd, _r, _c)
                elif _hl is not None and not _hl.empty:
                    # The block predates the drawdown series: the next breadth run redoes it.
                    breadth_charts.no_data(fig, _r, _c, "Not stored yet - added by the next breadth run")
                else:
                    breadth_charts.no_data(fig, _r, _c, _missing)
                _r, _c = _pos[("perf", _m)]
                if _perf is not None and not _perf.empty:
                    breadth_charts.add_performance(fig, _perf, _r, _c, _name, _bench)
                else:
                    breadth_charts.no_data(fig, _r, _c, _perf_missing)

            breadth_charts.style(fig, height=2400 if _mobile else 1200, mobile=_mobile)
            st.plotly_chart(fig, width="stretch", key="breadth_index_chart",
                            config=breadth_charts.plotly_config(_mobile))
            st.caption("% Down From 52-Week High: the share of the index's stocks whose close is at least 10%, "
                       "20%, 30% or 40% below their highest close of the last 52 weeks (a correction, a bear "
                       "market, deeper). Each line includes the ones below it, so they never cross; stocks with "
                       "under a year of history are left out, as in the highs / lows.")

            # Row four (2026-10-28): each column's index, its members as the
            # quarterly job last stored them.
            render_results_row([("Nifty 500", _results_members.get("INDIA") or [], None, None),
                                (right_index_label, _results_members.get(right_breadth_key) or [], None, None)],
                               "breadth_index_results_chart")

        # --- Watchlist breadth (2026-10-14; split in two 2026-10-15) --------------
        # The same three charts as above, over the stocks of a watchlist or
        # combined group, against any index_registry index -- twice, side by
        # side like the index view: India Invested on the left and US Invested on
        # the right by default (owner, 2026-10-15), each with its own pickers.
        # Built from dashboard_perf.json's closes (every watchlist's tickers, 6
        # years) with breadth_math.compute_breadth -- the maths the index-breadth
        # job uses, so a stock is counted the same way in both. No live fetch.
        st.divider()
        st.subheader("Watchlist Breadth")
        _wb_labels = {k: v.get("label", k) for k, v in markets_registry_now.items()}
        _wb_labels.update(combined_display_label_by_key)
        _wb_options = list(_wb_labels)
        # {label: (benchmark ticker, market_breadth.json key)}, every index_registry
        # index (Nifty 50, Midcap 150 and Smallcap 250 joined on 2026-10-28).
        _wb_benchmarks = {ix["label"]: (ix["benchmark"], ix["key"]) for ix in index_registry.INDEXES}
        _perf_markets = perf_data.get("markets") or {}
        # dashboard_perf.json's "benchmarks" holds every selectable index once
        # (QQQ is in no market block); a market block's own copy is a fallback.
        _bench_blocks = {"benchmarks": perf_data.get("benchmarks") or {}, **_perf_markets}
        _wb_cutoff = pd.Timestamp.now().normalize() - pd.DateOffset(months=months)

        def _watchlist_side(side, default_key, column):
            """One half: its pickers (drawn in `column`) and its panels' data."""
            with column:
                wb_key = st.selectbox(
                    "Watchlist", _wb_options, format_func=lambda k: _wb_labels.get(k, k),
                    index=_wb_options.index(default_key) if default_key in _wb_options else 0,
                    key=f"breadth_watchlist_{side}")
                # A group is its members' stocks together, each counted once.
                members = combined_markets_by_key.get(wb_key, [wb_key])
                tickers = list(dict.fromkeys(t for m in members for t in watchlists_now.get(m, []) if t))
                # Keyed per side and watchlist, so each keeps its own choice; the
                # default is the index of the exchange most of its stocks list on
                # (Nifty 500 for India Invested, S&P 500 for US Invested). A
                # dropdown since 2026-10-28: six radio buttons do not fit half a page.
                india_share = sum(t.endswith((".NS", ".BO")) for t in tickers) / max(len(tickers), 1)
                _bench_key = f"breadth_benchmark_{side}_{wb_key}"
                if st.session_state.get(_bench_key) not in (None, *_wb_benchmarks):
                    del st.session_state[_bench_key]
                bench_label = st.selectbox("Benchmark", list(_wb_benchmarks),
                                           index=list(_wb_benchmarks).index("Nifty 500" if india_share > 0.5 else "S&P 500"),
                                           key=_bench_key)
            bench, bench_market = _wb_benchmarks[bench_label]
            name = _wb_labels.get(wb_key, wb_key)
            out = {"name": name, "bench_label": bench_label, "radio_key": f"breadth_benchmark_{side}_{wb_key}",
                   "tickers": tickers, "bench_market": bench_market, "wb_key": wb_key}
            closes, missing = assemble_closes(_perf_markets, tickers)
            wb = compute_breadth(closes, since=_wb_cutoff) if not closes.empty else None
            if not tickers:
                out["empty"] = f"{name} has no stocks"
                return out
            if not wb or not wb["history"]:
                out["empty"] = f"Not enough stored price history for {name} yet"
                return out
            df_ema = pd.DataFrame({"Date": pd.to_datetime(list(wb["history"])),
                                   "% Above 200d SMA": list(wb["history"].values()),
                                   "% Above 50d SMA": [wb["history_50"].get(d) for d in wb["history"]]})
            df_hl = pd.DataFrame({"Date": pd.to_datetime(list(wb["highs_history"])),
                                  "% New Highs": list(wb["highs_history"].values()),
                                  "% New Lows": list(wb["lows_history"].values())})
            df_dd = breadth_charts.drawdown_frame(wb.get("drawdown_history"))
            df_idx, _, df_idx_dd = format_json_breadth(_breadth_block(bench_market), months)
            bench_closes, _ = assemble_closes(_bench_blocks, [bench])
            df_perf = None
            if not bench_closes.empty:
                # A list may hold the benchmark itself (SPY); join only when it
                # doesn't, or the duplicate column raises.
                panel = closes if bench in closes.columns else closes.join(bench_closes, how="outer")
                df_perf = calculate_portfolio_returns(panel, list(closes.columns), bench,
                                                      weights=None, filter_months=months)
            out.update(df_ema=df_ema, df_hl=df_hl, df_idx=df_idx, df_dd=df_dd, df_idx_dd=df_idx_dd, df_perf=df_perf, titles=(
                f"{name}: % Above 200-Day SMA ({get_last_date(df_ema)}: {wb['pct_above']:.1f}%"
                f"{_fifty(df_ema)}, Captured: {wb['total']}) vs {bench_label} "
                f"{get_val(df_idx, '% Above 200d SMA')}%",
                f"{name}: 52-Week Highs vs Lows ({get_last_date(df_hl)}: Highs "
                f"{get_val(df_hl, '% New Highs')}%, Lows {get_val(df_hl, '% New Lows')}%)",
                f"{name}: % Down From 52-Week High ({get_last_date(df_dd)}: {_down_figures(df_dd)}) vs {bench_label} "
                f"≥20% {get_val(df_idx_dd, '% Down 20%')}%",
                f"{name} vs {bench_label} ({get_perf(df_perf)})"))
            note = (f"**{name}**: {len(tickers)} stocks; {wb['total']} have the 200 days of history the "
                    f"line needs, so each one moves it by {100 / max(wb['total'], 1):.1f} points.")
            if missing:
                note += (f" {len(missing)} {'has' if len(missing) == 1 else 'have'} no stored prices yet "
                         "(added since the last market-breadth run) and "
                         f"{'is' if len(missing) == 1 else 'are'} left out.")
            out["note"] = note
            return out

        col_left, col_right = st.columns(2)
        _sides = [_watchlist_side("left", "india_invested", col_left),
                  _watchlist_side("right", "us_invested", col_right)]

        # The invested lists' reads (owner, 2026-10-31): what each panel's charts say for the owner of the list,
        # set in the market read, with key takeaways. Behind an (i) button per panel like the index reads above;
        # written for India Invested and US Invested, so another list picked in a panel says so instead.
        _list_read_data = market_read.load_market_read()
        for _lcol, _sd, _lstate in ((col_left, _sides[0], "list_read_open_left"), (col_right, _sides[1], "list_read_open_right")):
            with _lcol:
                _lkey = _sd.get("wb_key")
                if _lkey not in market_read.LIST_READ_KEYS:
                    st.caption("Reads are written for India Invested and US Invested only.")
                    continue
                st.button(f"ⓘ {_sd['name']} read", key=f"{_lstate}_button", on_click=_flip_market_read, args=(_lstate,),
                          help="What this list's charts say, in the market around it, with key takeaways "
                               "(Nifty 6:30 AM ET, US 5:30 PM ET).")
                if st.session_state.get(_lstate):
                    with st.container(border=True):
                        _lix = index_registry.BY_KEY.get(market_read.LIST_READ_KEYS[_lkey]) or {}
                        st.markdown(market_read.box_markdown(
                            market_read.latest_entry(_list_read_data, _lkey, "lists"), _sd["name"],
                            "6:30 AM ET" if _lix.get("region") == "INDIA" else "5:30 PM ET"))
        # Only each side's selected watchlist's radio is drawn, and Streamlit drops
        # a widget's state on any run that does not draw it -- so the others'
        # choices are re-assigned here or each would reset on the next switch.
        # Not the drawn ones: re-assigning a widget drawn with an index= warns.
        _drawn = {sd["radio_key"] for sd in _sides}
        for _k in [k for k in st.session_state if str(k).startswith("breadth_benchmark_")]:
            if _k not in _drawn:
                st.session_state[_k] = st.session_state[_k]

        def _wb_title(sd, i):
            if "titles" not in sd:
                return [f"{sd['name']}: % Above 200-Day SMA", f"{sd['name']}: 52-Week Highs vs Lows",
                        f"{sd['name']}: % Down From 52-Week High", f"{sd['name']} vs {sd['bench_label']}"][i]
            # Two lines on desktop too, like the index charts (2026-10-28).
            return sd["titles"][i].replace(" (", "<br>(", 1)

        # Desktop: a 4x2 grid, one side per column. Phone: eight panels stacked,
        # the left side's four first. The drawdown row (2026-10-30) is third, as
        # in the index charts.
        if _mobile:
            _wb_pos = {(c, r): (c * 4 + r + 1, 1) for c in (0, 1) for r in range(4)}
            fig_wb = make_subplots(rows=8, cols=1, shared_xaxes="all", vertical_spacing=0.04,
                                   subplot_titles=[_wb_title(_sides[c], r) for c in (0, 1) for r in range(4)])
        else:
            _wb_pos = {(c, r): (r + 1, c + 1) for c in (0, 1) for r in range(4)}
            fig_wb = make_subplots(rows=4, cols=2, shared_xaxes="all", vertical_spacing=0.07,
                                   horizontal_spacing=0.05,
                                   subplot_titles=[_wb_title(_sides[c], r) for r in range(4) for c in (0, 1)])
        for c, sd in enumerate(_sides):
            (r1, c1), (r2, c2), (r3, c3), (r4, c4) = (_wb_pos[(c, r)] for r in range(4))
            if "empty" in sd:
                for rr, cc in ((r1, c1), (r2, c2), (r3, c3), (r4, c4)):
                    breadth_charts.no_data(fig_wb, rr, cc, sd["empty"])
                continue
            breadth_charts.add_breadth(fig_wb, sd["df_ema"], r1, c1, overlay=sd["df_idx"],
                                       overlay_name=sd["bench_label"], show_50=show_50)
            breadth_charts.add_highs_lows(fig_wb, sd["df_hl"], r2, c2)
            if not sd["df_dd"].empty:
                breadth_charts.add_drawdown(fig_wb, sd["df_dd"], r3, c3, overlay=sd["df_idx_dd"],
                                            overlay_name=sd["bench_label"])
            else:
                breadth_charts.no_data(fig_wb, r3, c3, f"Not enough stored price history for {sd['name']} yet")
            if sd["df_perf"] is not None and not sd["df_perf"].empty:
                breadth_charts.add_performance(fig_wb, sd["df_perf"], r4, c4, sd["name"], sd["bench_label"])
            else:
                breadth_charts.no_data(fig_wb, r4, c4, f"No {sd['bench_label']} price series stored yet")
        breadth_charts.style(fig_wb, height=2400 if _mobile else 1200, mobile=_mobile)
        st.caption(" ".join(sd["note"] for sd in _sides if "note" in sd)
                   + " Returns are each list equal-weighted and rebalanced daily, price only -- a "
                     "hindsight view of today's members, like the curves above.")
        st.plotly_chart(fig_wb, width="stretch", key="breadth_watchlist_chart",
                        config=breadth_charts.plotly_config(_mobile))
        # Row four for each watchlist, its benchmark index's median in the hover.
        render_results_row([(sd["name"], sd["tickers"], _results_members.get(sd["bench_market"]) or None,
                             sd["bench_label"]) for sd in _sides], "breadth_watchlist_results_chart")
        st.caption("Quarterly results: each bar is the MEDIAN company's growth -- revenue, profit (reported, "
                   "one-offs included) and EPS -- on the same quarter a year earlier (YoY) or the quarter before "
                   "(QoQ); the amber line is the median OPM, operating profit after depreciation over revenue "
                   "(right axis). Quarters are calendar quarters (an Indian company's Q2 FY27 is Sep '26). A "
                   "company with a loss or zero in the base quarter is left out of that growth figure, and one "
                   "whose share count jumped (a bonus issue or split) out of EPS growth; banks have no OPM on "
                   "Yahoo. A figure from fewer than 5 companies, or under 30% of those that reported the quarter, "
                   "is left out; a company whose base quarter is missing on Yahoo (a hole in its data, such as "
                   "Sep '25 for most Indian companies) is left out of that 30%, and the quarter is then drawn "
                   "light, the hover saying how many. A light, outlined quarter is still being reported. "
                   "Yahoo serves about five quarters "
                   "per company; three years of quarters are kept, so YoY fills in one quarter per results "
                   "season up to two years of bars (8)."
                   + (f" Results as of {results_data.get('as_of')}." if results_data.get("as_of") else ""))

        st.divider()
        st.subheader("Watchlist news digest")
        st.caption(
            "Major announcements, developments, and stock moves for your watchlist tickers in the "
            "last 7 days, summarized via Gemini (Google Search grounding). Runs twice a week, "
            "Sunday and Wednesday at 6:00 PM ET, via GitHub Actions and is also sent to Discord — "
            "this tab just shows the same result."
        )
        news_data = load_news_summary()

        # ── News scope selector ─────────────────────────────────────────────────
        # Controls which watchlists are included when the news pipeline runs.
        # The selection is persisted in settings.json so GitHub Actions picks it
        # up on the next scheduled run (after pushing settings to GitHub).
        # The combined GROUPS come first, then the individual watchlists. Selecting
        # a group stores the GROUP key ("all_invested"), not today's members, so
        # editing that group's membership on its combined tab re-scopes news
        # automatically -- see news_summary.resolve_news_scope, which expands it at
        # run time.
        _all_news_market_opts = {}
        for _gkey, _glabel in COMBINED_TAB_DEFS:
            _members = combined_markets_by_key.get(_gkey) or []
            _all_news_market_opts[f"{_glabel} (group of {len(_members)})"] = _gkey
        for mkt in market_keys_now:
            _all_news_market_opts[markets_registry_now.get(mkt, {}).get("label", mkt)] = mkt
        _label_by_scope_key = {v: k for k, v in _all_news_market_opts.items()}

        _saved_scope_keys = settings_now.get("news_watchlist_scope", [])
        # An empty setting MEANS the default group, so show it selected rather than
        # showing an empty box that silently behaves like something.
        _effective_scope_keys = _saved_scope_keys or [DEFAULT_NEWS_SCOPE_GROUP]
        _shown_scope_keys = [k for k in _effective_scope_keys if k in _label_by_scope_key]
        _saved_scope_labels = [_label_by_scope_key[k] for k in _shown_scope_keys]
        _selected_scope_labels = st.multiselect(
            "📋 News scope — watchlists included in the digest",
            options=list(_all_news_market_opts.keys()),
            default=_saved_scope_labels,
            key="news_scope_select",
            help=(
                "Groups expand to their member watchlists when the digest runs, so changing a "
                "group's membership re-scopes news automatically. Clearing the box falls back to "
                "All Invested. Saved to settings.json and pushed automatically, so the next "
                "scheduled run uses it."
            ),
        )
        _new_scope_keys = [_all_news_market_opts[lbl] for lbl in _selected_scope_labels]
        # Saved only when the box differs from BOTH what is saved and what it was
        # shown with. Comparing with the raw saved value alone wrote the default out
        # on the first News visit of every fresh setup (a settings.json commit
        # nobody asked for); comparing with what is shown alone would loop after
        # the box is cleared (saved [] is shown as the default group).
        if _new_scope_keys != _saved_scope_keys and _new_scope_keys != _shown_scope_keys:
            settings_now["news_watchlist_scope"] = _new_scope_keys
            save_settings(settings_now)
            st.rerun()

        # What that selection actually resolves to, with ticker counts -- a group
        # name alone doesn't tell you how much the next run will cover.
        _resolved_markets = resolve_news_scope(_new_scope_keys, watchlists_now, combined_markets_by_key)
        _resolved_bits = [
            f"{markets_registry_now.get(m, {}).get('label', m)} ({len(watchlists_now.get(m, []))})"
            for m in _resolved_markets
        ]
        st.caption(
            f"Next run covers {len(_resolved_markets)} watchlist(s), "
            f"{sum(len(watchlists_now.get(m, [])) for m in _resolved_markets)} ticker slots: "
            + ", ".join(_resolved_bits)
        )

        # The search, filter and collation models, their tries and thinking budgets are edited in the
        # sidebar's Settings · Models (model_settings.py): one place, instead of copies of the same
        # setting drawn here and on every tab (each copy used to save its stale value back).
        col1, col2 = st.columns([2, 6])
        with col1:
            if st.button("🔄 Refresh News", width="stretch"):
                token, repo, _ = get_github_config(st.secrets)
                if token and repo:
                    ok, msg = trigger_github_workflow(token, repo, "news-summary.yml")
                    if ok:
                        st.success(f"News refresh started in background! [View live logs on GitHub](https://github.com/{repo}/actions/workflows/news-summary.yml) (about an hour)")
                    else:
                        st.error(f"Failed to start refresh: {msg}")
                else:
                    st.error("Missing GITHUB_TOKEN or GITHUB_REPO in secrets.")
        with col2:
            st.caption("Models: sidebar → ⚙️ Settings · Models (News · search, filter, collation).")

        if not news_data:
            st.info(
                "No news summary yet. It's generated once a day by the scheduled GitHub Actions "
                "workflow (`news-summary.yml`) — nothing to do here until the first scheduled run, "
                "or trigger it manually using the button above."
            )
        else:
            st.caption(f"As of {news_data.get('as_of', '—')}")
            for market in market_keys_now:
                entry = news_data.get("markets", {}).get(market)
                if not entry:
                    continue
                st.markdown(f"### {markets_registry_now.get(market, {}).get('label', MARKET_LABELS.get(market, market))}")
                # `$` escaped: Streamlit renders $...$ as LaTeX, so a bullet quoting
                # two dollar amounts ("raised $5B ... valued at $60B") came out as
                # italic math with the text between them run together.
                # Each bullet ends in links to its stock's sources (owner, 2026-11-01: here,
                # not in Discord -- news_summary.summary_with_source_links). Dollars are
                # escaped first, so a link's URL is never touched.
                _with_links = summary_with_source_links(
                    {**entry, "summary": _escape_markdown_dollars(entry.get("summary") or "_No summary available._")})
                st.markdown(_with_links)

                # Per-ticker run health. Without this a quiet news day and a run
                # where every search errored look identical -- both render as one
                # short "no major news" line. Absent on digests generated before
                # the counters existed, hence the `if counts`.
                counts = entry.get("counts") or {}
                if counts:
                    bits = [f"{counts.get('material', 0)} with news",
                            f"{counts.get('quiet', 0)} quiet"]
                    if counts.get("degraded"):
                        bits.append(f"⚠️ {counts['degraded']} unfiltered (AI filter failed)")
                    if counts.get("failed"):
                        # Since 2026-11-22 a stock whose news filter failed on every model is counted as failed
                        # too (its raw search text is never shown or posted); `filter_failed` says how many.
                        _ff = counts.get("filter_failed", 0)
                        bits.append(f"⚠️ {counts['failed']} could not be checked"
                                    + (f" ({_ff} filter error{'s' if _ff != 1 else ''})" if _ff else ""))
                    if counts.get("fund_skipped"):
                        bits.append(f"{counts['fund_skipped']} fund(s) skipped")
                    # The editor (Stage 3) failing was invisible here. "fallback":
                    # every model failed and the code formatted the bullets;
                    # "degraded": an older digest whose raw notes went out.
                    _collate = entry.get("collate_status", "ok")
                    if _collate == "fallback":
                        bits.append("⚠️ editor failed -- notes formatted automatically")
                    elif _collate == "degraded":
                        bits.append("⚠️ editor failed -- raw notes shown")
                    # Tickers Stage 2 judged material but Stage 3 left out of the
                    # digest. Surfaced because "8 with news" over a one-bullet
                    # summary is exactly the discrepancy that hid this bug.
                    # These are no longer lost -- their Stage 2 notes are appended
                    # verbatim to the digest above under "Not folded in by the
                    # editor" -- so the caption says what happened rather than
                    # warning about a disappearance.
                    _dropped = entry.get("collation_dropped") or []
                    if _dropped:
                        bits.append(f"{len(_dropped)} shown as raw notes ({', '.join(_dropped[:4])}"
                                    + ("…" if len(_dropped) > 4 else "") + ")")
                    st.caption(" · ".join(bits))

                sources = entry.get("sources") or []
                if sources:
                    with st.expander(f"Sources ({len(sources)})"):
                        for s in sources:
                            title = s.get("title") or s.get("url")
                            st.markdown(f"- [{_escape_markdown_dollars(title)}]({s.get('url')})")
                st.divider()

with tab_alerts, _Contained("The Alert Rules tab"):
    st.subheader("Alert rules")
    st.caption(
        "Each rule has a name, a scope, and one or more conditions. Conditions compare any "
        "metric to another metric or a fixed value — the same building blocks as the watchlist "
        "custom filters — and chain together with AND/OR, evaluated left to right "
        "(e.g. cond1 AND cond2 AND cond3 OR cond4). An alert fires once when the combined "
        "condition becomes true, not every day it stays true. The daily check "
        "(alert_check.py / GitHub Actions) sends these to Discord — this tab is for building "
        "rules and previewing what would fire right now."
    )

    combined_tickers = [t for mkt in market_keys_now for t in watchlists_now.get(mkt, [])]
    combined_results = [r for mkt in market_keys_now for r in per_market.get(mkt, [])]

    # Helper maps used by the per-section playlist pickers below.
    # Computed once here so both the Preview and Wrap-up sections share the same
    # label↔key translation without duplicating the registry call.
    _alert_mkt_label_to_key = {markets_registry_now[mkt]["label"]: mkt for mkt in market_keys_now}
    _alert_mkt_all_labels = list(_alert_mkt_label_to_key.keys())

    filterable_metrics_alert = get_all_filterable_metrics(settings_now)
    metric_names_alert = list(filterable_metrics_alert.keys())
    metric_labels_alert = {v: k for k, v in filterable_metrics_alert.items()}
    metric_defs_alert = metric_definitions(settings_now, ema_col_labels(settings_now))

    rules = load_rules()
    rule_by_id_alert = {r["id"]: r for r in rules}

    # ── Rule builder ────────────────────────────────────────────────────────
    st.markdown("**Add a rule**")

    if "draft_rule_conditions" not in st.session_state:
        st.session_state.draft_rule_conditions = []

    top1, top2, top3 = st.columns([2, 3, 1.3])
    market_scope_label_to_key = {f"{markets_registry_now[mkt]['label']} watchlist": mkt for mkt in market_keys_now}
    market_scope_key_to_label = {v: k for k, v in market_scope_label_to_key.items()}
    scope_options = ["All watchlist"] + list(market_scope_label_to_key.keys()) + combined_tickers
    scope_choice = top1.selectbox("Scope", scope_options, key="rule_scope")
    rule_name = top2.text_input("Name (optional)", key="rule_name", placeholder="e.g. Stage 2 breakout")
    rule_color_ui = top3.selectbox(
        "Color", RULE_COLOR_UI_OPTIONS, key="rule_color",
        help="Colors the rule's number in every watchlist's Alerts column, and orders it "
             "green-first/red-last within a ticker's cell.",
    )

    if st.session_state.draft_rule_conditions:
        st.caption("Conditions in this rule so far:")
        st.session_state.draft_rule_conditions, dr_changed = render_condition_list(
            st.session_state.draft_rule_conditions, "dr", metric_labels_alert,
            filterable_metrics_alert, rule_by_id=rule_by_id_alert,
            available_rules=rules, definitions=metric_defs_alert,
        )
        if dr_changed:
            # Draft lives in session_state only -- nothing to persist until
            # "Save rule".
            st.rerun()

    st.markdown("Add a condition to this rule:" if not st.session_state.draft_rule_conditions
                else "Add another condition:")
    if st.session_state.draft_rule_conditions:
        dr_logic = st.radio(
            "Combine with the condition(s) above using", ["AND", "OR"],
            key="dr_logic", horizontal=True,
        )
    else:
        dr_logic = "AND"

    new_cond = render_condition_builder("dr", metric_names_alert, filterable_metrics_alert, dr_logic,
                                        available_rules=rules, definitions=metric_defs_alert)
    if new_cond:
        st.session_state.draft_rule_conditions.append(new_cond)
        st.rerun()

    st.markdown("**Alert mode & schedule**")
    day_options = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    day_code_map = dict(zip(day_options, DAY_CODES))
    inv_day_map = {v: k for k, v in day_code_map.items()}
    hours_list = [f"{h:02d}" for h in ALLOWED_HOURS]
    default_day_labels = [inv_day_map[d] for d in DEFAULT_DAYS]

    dr_alert_mode = st.radio(
        "Alert mode", ["Scheduled Discord alert", "Scan only (no alert)"],
        key="rule_mode", horizontal=True,
        help="Scheduled Discord alert sends Discord pings when due. Scan only never sends "
             "Discord pings but stays available to filter watchlists by, in the market tabs above.",
    )
    if dr_alert_mode == "Scheduled Discord alert":
        sc1, sc2 = st.columns([3, 1.2])
        dr_days_labels = sc1.multiselect("Days (ET)", options=day_options, default=default_day_labels, key="rule_sched_days")
        dr_hour = sc2.selectbox(
            "Time (ET)", options=hours_list, index=hours_list.index("21"),
            format_func=lambda h: HOUR_LABELS.get(int(h), h), key="rule_sched_hour",
        )
        st.caption(
            "The alert check runs once a day at 9:00 PM ET (kept to 1x/day to save on GitHub "
            "Actions minutes) — pick which day(s) it should check on."
        )
    else:
        dr_days_labels, dr_hour = [], "21"

    # Only meaningful for a rule that actually pings Discord -- a scan-only rule
    # never sends, so the choice would be inert. Hidden rather than disabled,
    # matching how the schedule controls above already behave.
    if dr_alert_mode == "Scheduled Discord alert":
        dr_notify_mode = st.radio(
            "What to send", list(NOTIFY_MODES), key="rule_notify_mode", horizontal=True,
            format_func=lambda m: NOTIFY_MODE_LABELS[m],
            help="Incremental pings only tickers that NEWLY started matching, and stays "
                 "silent when nothing changed. Full pings every ticker matching right now, "
                 "on every run the rule is due -- a daily status report rather than a "
                 "change feed. Incremental is the default and is how every existing rule behaves.",
        )
    else:
        dr_notify_mode = "incremental"

    save_col, clear_col = st.columns([1, 1])
    if save_col.button("Save rule", type="primary"):
        if not st.session_state.draft_rule_conditions:
            st.error("Add at least one condition first.")
        else:
            if scope_choice == "All watchlist":
                scope_val = "ALL"
            elif scope_choice in market_scope_label_to_key:
                scope_val = market_scope_label_to_key[scope_choice]
            else:
                scope_val = scope_choice
            if dr_alert_mode == "Scheduled Discord alert":
                sched_days = [day_code_map[d] for d in dr_days_labels] if dr_days_labels else list(DEFAULT_DAYS)
                new_schedule = {"type": "scheduled", "days": sched_days, "time_et": f"{dr_hour}:00"}
            else:
                new_schedule = {"type": "none", "days": list(DEFAULT_DAYS), "time_et": "21:00"}
            new_rule = {
                "id": uuid.uuid4().hex[:8],
                "name": st.session_state.get("rule_name", "").strip(),
                "scope": scope_val,
                "conditions": list(st.session_state.draft_rule_conditions),
                "enabled": True,
                "schedule": new_schedule,
                "color": RULE_COLOR_UI_TO_VALUE[rule_color_ui],
                "notify_mode": dr_notify_mode,
            }
            rules.append(new_rule)
            save_rules(rules)
            st.session_state.draft_rule_conditions = []
            st.success("Rule added.")
            st.rerun()
    if clear_col.button("Clear draft"):
        st.session_state.draft_rule_conditions = []
        st.rerun()

    # ── Current rules ───────────────────────────────────────────────────────
    st.markdown("**Current rules**")
    if not rules:
        st.info("No rules yet — add one above.")
    else:
        search_col, count_col = st.columns([3, 1])
        rule_search = search_col.text_input(
            "Search rules", key="rule_search", placeholder="name, scope, or a metric it uses",
            help="Matches the rule name, its scope, and the labels of every metric its "
                 "conditions reference — so searching 'adx' finds any rule built on ADX.",
        )

        def _rule_haystack(r):
            """Name + scope + every metric label the rule references, so a
            search can find a rule by what it TESTS and not just what it was
            named -- most of these names don't mention their metrics."""
            bits = [r.get("name") or "", str(r.get("scope") or "")]
            for c in flatten_conditions(r.get("conditions", [])):
                for mk in (c.get("metric_a"), c.get("metric_b")):
                    if mk:
                        bits.append(metric_labels_alert.get(mk, mk))
                if c.get("type") == "rule":
                    ref = rule_by_id_alert.get(c.get("rule_id"), {})
                    bits.append(ref.get("name") or "")
            return " ".join(bits).lower()

        visible_rules = ([r for r in rules if rule_search.strip().lower() in _rule_haystack(r)]
                         if rule_search.strip() else rules)
        count_col.metric("Shown", f"{len(visible_rules)}/{len(rules)}")

        def _arrange_bucket(r):
            if not r.get("enabled", True):
                return 3
            return {"green": 0, "red": 2}.get(r.get("color"), 1)

        if st.button(
            "↕️ Auto-arrange: green → red → disabled", key="auto_arrange_rules",
            help="One-click default order (each group keeps its current relative order). "
                 "Use ▲/▼ on individual rules below to fine-tune from there.",
        ):
            rules = sorted(rules, key=_arrange_bucket)
            save_rules(rules)
            st.rerun()

        if not visible_rules:
            st.info(f"No rule matches “{rule_search}”.")

        for rule in visible_rules:
            scope_label = {"ALL": "All watchlist", **market_scope_key_to_label}.get(rule.get("scope"), rule.get("scope"))
            name_label = rule.get("name") or "(unnamed)"
            n_conds = len(rule.get("conditions", []))
            sched_summary = describe_schedule(rule)
            # Only "full" renders a marker -- incremental is the default and
            # tagging every rule would be noise (see describe_notify_mode).
            nm_summary = describe_notify_mode(rule)
            expander_title = (f"{name_label} — {scope_label} ({n_conds} condition{'s' if n_conds != 1 else ''})"
                              f" | {sched_summary}" + (f" | {nm_summary}" if nm_summary else ""))
            # Status the title never carried: a disabled rule and a scan-only
            # rule used to look identical when collapsed.
            if not rule.get("enabled", True):
                status_icon = "⏸️"
            elif rule.get("schedule", {}).get("type") == "none":
                status_icon = "🔍"
            else:
                status_icon = "✅"

            exp_key = f"rule_exp_{rule['id']}"

            # Re-open a rule that asked to stay open before it reran.
            #
            # Streamlit keeps the expander's open/closed state under `key`,
            # which survives an ordinary st.rerun() -- but NOT a rerun in
            # which `icon` changes value. Changing icon re-creates the
            # element and its tracked state goes with it. Toggling Enabled
            # flips the icon (⏸️ <-> ✅), so the single most common action
            # collapsed the very rule you were working on. Verified in a
            # browser: a rerun that leaves the icon alone (Run preview,
            # editing a condition) keeps the rule open; only the icon change
            # closes it.
            #
            # The flag is a SEPARATE key, and is consumed here BEFORE the
            # expander is created -- Streamlit forbids writing a widget's own
            # session_state key once that widget exists in the current run,
            # so the handlers below can't set exp_key themselves.
            if st.session_state.get("_reopen_rule") == rule["id"]:
                st.session_state[exp_key] = True
                del st.session_state["_reopen_rule"]

            # key= + on_change="rerun" keeps the open/closed state in
            # st.session_state, so it survives the st.rerun() that every
            # action in this body triggers -- previously the expander
            # slammed shut on each one and you lost your place. The .open
            # guard also means the 16 rules you AREN'T looking at skip
            # building a full condition builder each (a 50+ option metric
            # selectbox, two radios and two number inputs apiece).
            exp = st.expander(expander_title, key=exp_key,
                              on_change="rerun", icon=status_icon)
            # Set by each handler that is about to st.rerun(), so the rule
            # comes back open. Deliberately NOT set unconditionally here:
            # collapsing the expander yourself also reruns, and a blanket
            # flag would force it straight back open and make the rule
            # impossible to close.
            def keep_open(_rid=rule["id"]):
                st.session_state["_reopen_rule"] = _rid

            with exp:
                if not exp.open:
                    continue
                # The chain summary used to render here too; it now lives in
                # render_condition_list below, next to the controls that act
                # on it, instead of appearing twice per rule.
                if not rule.get("conditions"):
                    st.warning("This rule has no conditions (from an older rule format) — delete it and re-add with the current builder.")
                if rule.get("scope") != "ALL" and rule.get("scope") not in market_scope_key_to_label:
                    st.markdown(f"Ticker: [{rule['scope']}]({tradingview_url(rule['scope'])})")

                en_col, up_col, dn_col, dup_col, del_col = st.columns([1, 0.6, 0.6, 1, 1])
                enabled = en_col.checkbox("Enabled", value=rule.get("enabled", True), key=f"en_{rule['id']}")
                if enabled != rule.get("enabled", True):
                    rule["enabled"] = enabled
                    save_rules(rules)
                    keep_open()
                    st.rerun()
                # Reorder acts on the FULL rules list (same rules.index(rule)
                # lookup Duplicate below uses to place a clone), not the
                # filtered visible_rules -- disabled while a search is active
                # so "move up" always means the same thing as what's on
                # screen: the whole, unfiltered list.
                _searching = bool(rule_search.strip())
                _idx = rules.index(rule)
                if up_col.button("▲", key=f"ord_up_{rule['id']}",
                                 disabled=(_idx == 0 or _searching),
                                 help="Move up" if not _searching else "Clear the search box to reorder"):
                    rules[_idx - 1], rules[_idx] = rules[_idx], rules[_idx - 1]
                    save_rules(rules)
                    keep_open()
                    st.rerun()
                if dn_col.button("▼", key=f"ord_dn_{rule['id']}",
                                 disabled=(_idx == len(rules) - 1 or _searching),
                                 help="Move down" if not _searching else "Clear the search box to reorder"):
                    rules[_idx], rules[_idx + 1] = rules[_idx + 1], rules[_idx]
                    save_rules(rules)
                    keep_open()
                    st.rerun()
                if dup_col.button("⧉ Duplicate", key=f"dup_{rule['id']}",
                                  help="Copy this rule and its conditions into a new, disabled rule"):
                    clone = copy.deepcopy(rule)
                    clone["id"] = uuid.uuid4().hex[:8]
                    clone["name"] = f"{rule.get('name') or '(unnamed)'} (copy)"
                    # Disabled, and out of the weekly wrap-up: a copy exists
                    # to be edited, and shouldn't start pinging Discord (or
                    # double-counting a stock in the Sunday roll-up) with
                    # whatever conditions it was cloned from.
                    clone["enabled"] = False
                    clone["weekly_wrapup"] = False
                    rules.insert(rules.index(rule) + 1, clone)
                    save_rules(rules)
                    st.session_state[f"rule_exp_{clone['id']}"] = True
                    st.rerun()
                # Two steps (2026-11-22): one click used to delete the rule at once
                # and the end-of-run push sent the deletion to the data repo, with
                # nothing to undo it from. The first click only asks; the confirm
                # names the rules and saved filters that refer to this one (a
                # {"type": "rule"} condition), which match nothing once it is gone.
                _del_flag = f"_confirm_del_{rule['id']}"
                if del_col.button("🗑 Delete rule", key=f"del_{rule['id']}"):
                    st.session_state[_del_flag] = True
                    keep_open()
                    st.rerun()
                if st.session_state.get(_del_flag):
                    _refs = _rule_references(rule["id"], rules)
                    _msg = f"Delete **{_escape_markdown_dollars(rule.get('name') or '(unnamed)')}**? This cannot be undone."
                    if _refs:
                        _msg += (" It is used by " + ", ".join(_escape_markdown_dollars(x) for x in _refs)
                                 + ", which will no longer match anything through it.")
                    st.warning(_msg)
                    cd1, cd2 = st.columns(2)
                    if cd1.button("Confirm delete", key=f"del_yes_{rule['id']}", type="primary"):
                        st.session_state.pop(_del_flag, None)
                        rules = [r for r in rules if r["id"] != rule["id"]]
                        save_rules(rules)
                        st.rerun()
                    if cd2.button("Cancel", key=f"del_no_{rule['id']}"):
                        st.session_state.pop(_del_flag, None)
                        keep_open()
                        st.rerun()

                st.markdown("**Name & scope**")
                nm_col, sc_col, cl_col = st.columns([2, 2, 1.3])
                edit_name = nm_col.text_input("Name", value=rule.get("name", ""), key=f"nm_{rule['id']}")
                scope_label_map = {"ALL": "All watchlist", **market_scope_key_to_label}
                scope_edit_options = ["All watchlist"] + list(market_scope_label_to_key.keys()) + combined_tickers
                current_scope_label = scope_label_map.get(rule.get("scope"), rule.get("scope"))
                if current_scope_label not in scope_edit_options:
                    scope_edit_options = [current_scope_label] + scope_edit_options
                edit_scope_label = sc_col.selectbox(
                    "Scope", scope_edit_options, index=scope_edit_options.index(current_scope_label),
                    key=f"sc_{rule['id']}",
                )
                edit_color_ui = cl_col.selectbox(
                    "Color", RULE_COLOR_UI_OPTIONS,
                    index=RULE_COLOR_UI_OPTIONS.index(RULE_COLOR_VALUE_TO_UI.get(rule.get("color"), "None")),
                    key=f"cl_{rule['id']}",
                )

                st.markdown("**Conditions**")
                edit_conds = rule.get("conditions", [])
                if edit_conds:
                    edit_conds, ec_changed = render_condition_list(
                        edit_conds, f"ec_{rule['id']}", metric_labels_alert,
                        filterable_metrics_alert, rule_by_id=rule_by_id_alert,
                        available_rules=rules, exclude_rule_id=rule["id"],
                        definitions=metric_defs_alert,
                    )
                    if ec_changed:
                        rule["conditions"] = edit_conds
                        save_rules(rules)
                        keep_open()
                        st.rerun()

                st.caption("Add a condition to this rule:" if not edit_conds else "Add another condition:")
                if edit_conds:
                    ec_logic = st.radio(
                        "Combine with the condition(s) above using", ["AND", "OR"],
                        key=f"ec_logic_{rule['id']}", horizontal=True,
                    )
                else:
                    ec_logic = "AND"

                new_edit_cond = render_condition_builder(
                    f"ec_{rule['id']}", metric_names_alert, filterable_metrics_alert, ec_logic,
                    available_rules=rules, exclude_rule_id=rule["id"], definitions=metric_defs_alert,
                )
                if new_edit_cond:
                    edit_conds.append(new_edit_cond)
                    rule["conditions"] = edit_conds
                    save_rules(rules)
                    keep_open()
                    st.rerun()

                st.markdown("**Alert mode & schedule**")
                curr_sched = rule.get("schedule", {"type": "scheduled", "days": DEFAULT_DAYS, "time_et": "21:00"})
                es_mode_options = ["Scheduled Discord alert", "Scan only (no alert)"]
                es_mode = st.radio(
                    "Alert mode", es_mode_options,
                    index=0 if curr_sched.get("type", "scheduled") == "scheduled" else 1,
                    key=f"es_mode_{rule['id']}", horizontal=True,
                )
                curr_days_codes = curr_sched.get("days", DEFAULT_DAYS)
                curr_days_labels = [inv_day_map[d] for d in curr_days_codes if d in inv_day_map]
                curr_time = curr_sched.get("time_et", "21:00")
                h_str = curr_time.split(":")[0] if ":" in curr_time else "21"
                h_norm = f"{int(h_str):02d}" if h_str.isdigit() and int(h_str) in ALLOWED_HOURS else "21"
                h_idx = hours_list.index(h_norm)

                if es_mode == "Scheduled Discord alert":
                    es_c1, es_c2 = st.columns([3, 1.2])
                    es_days_labels = es_c1.multiselect(
                        "Days (ET)", options=day_options, default=curr_days_labels, key=f"es_days_{rule['id']}"
                    )
                    es_hour = es_c2.selectbox(
                        "Time (ET)", options=hours_list, index=h_idx,
                        format_func=lambda h: HOUR_LABELS.get(int(h), h), key=f"es_h_{rule['id']}",
                    )
                else:
                    es_days_labels, es_hour = curr_days_labels, h_norm

                # Same reasoning as the new-rule form: only shown for a rule that
                # actually pings Discord. A scan-only rule keeps whatever it had,
                # so flipping it back to scheduled doesn't silently reset it.
                if es_mode == "Scheduled Discord alert":
                    es_notify_mode = st.radio(
                        "What to send", list(NOTIFY_MODES),
                        index=list(NOTIFY_MODES).index(notify_mode(rule)),
                        key=f"es_nm_{rule['id']}", horizontal=True,
                        format_func=lambda m: NOTIFY_MODE_LABELS[m],
                        help="Incremental pings only tickers that NEWLY started matching. "
                             "Full pings every ticker matching right now, on every due run.",
                    )
                else:
                    es_notify_mode = notify_mode(rule)

                # ONE save for every field that isn't already immediate.
                # Enabled and the conditions save on click; name, scope and
                # schedule used to need two SEPARATE buttons, so it was easy
                # to rename a rule, hit "Save schedule", and lose the rename.
                if st.button("💾 Save rule", key=f"rule_save_{rule['id']}", type="primary"):
                    if edit_scope_label == "All watchlist":
                        edit_scope_val = "ALL"
                    elif edit_scope_label in market_scope_label_to_key:
                        edit_scope_val = market_scope_label_to_key[edit_scope_label]
                    else:
                        edit_scope_val = edit_scope_label
                    rule["name"] = edit_name.strip()
                    rule["scope"] = edit_scope_val
                    rule["color"] = RULE_COLOR_UI_TO_VALUE[edit_color_ui]
                    rule["notify_mode"] = es_notify_mode
                    if es_mode == "Scheduled Discord alert":
                        new_sched_days = [day_code_map[d] for d in es_days_labels] if es_days_labels else list(DEFAULT_DAYS)
                        rule["schedule"] = {
                            "type": "scheduled",
                            "days": new_sched_days,
                            "time_et": f"{es_hour}:00",
                        }
                    else:
                        rule["schedule"] = {"type": "none", "days": curr_days_codes, "time_et": curr_time}
                    save_rules(rules)
                    keep_open()
                    st.success("Saved name, scope, color, schedule and send mode.")
                    st.rerun()

    # ── Preview ─────────────────────────────────────────────────────────────
    st.divider()
    st.markdown("**Preview: what would fire right now**")
    preview_cycle_ids = st.session_state.get("preview_cycle_ids", set())
    if preview_cycle_ids:
        cycle_names = [f"{rule_by_id_alert.get(rid, {}).get('name') or 'alert'} [{rid}]" for rid in sorted(preview_cycle_ids)]
        st.warning(
            f"⚠ Circular alert references detected: {', '.join(cycle_names)}. "
            "Those rule references are treated as not matching — break the cycle to use them."
        )
    # Playlist filter: placed right above the button so it's contextually clear
    _preview_mkt_filter = st.multiselect(
        "🎵 Playlist",
        options=_alert_mkt_all_labels,
        default=_alert_mkt_all_labels,
        key="preview_market_filter",
        help="Select which market(s) to scan. Defaults to all markets.",
    )
    _preview_mkt_keys = (
        [_alert_mkt_label_to_key[lbl] for lbl in _preview_mkt_filter]
        if _preview_mkt_filter else market_keys_now
    )
    filtered_results_preview = [r for mkt in _preview_mkt_keys for r in per_market.get(mkt, [])]
    if not _preview_mkt_filter:
        st.caption("⚠ No markets selected — all markets will be used.")
    if st.button("Run preview"):
        preview, preview_cycle_ids = preview_rules(rules, filtered_results_preview)
        st.session_state.preview_cycle_ids = preview_cycle_ids
        st.session_state.preview_active = [p for p in preview if p["is_true_now"]]
        st.session_state.preview_as_of = as_of
        # Remember which markets were used so we can warn on stale results
        st.session_state.preview_market_keys = list(_preview_mkt_keys)

    active = st.session_state.get("preview_active")
    if active is not None:
        # Warn if the market filter changed since the last run
        _prev_mkt_keys = st.session_state.get("preview_market_keys")
        if _prev_mkt_keys is not None and sorted(_prev_mkt_keys) != sorted(_preview_mkt_keys):
            _prev_labels = ", ".join(
                markets_registry_now.get(k, {}).get("label", k) for k in _prev_mkt_keys
            )
            st.info(
                f"ℹ Results below are from the previous filter: **{_prev_labels}**. "
                "Click **Run preview** again to refresh with the current selection."
            )
        if not active:
            st.write("No rule conditions are currently true.")
        else:
            rows_preview = []
            for p in active:
                market_key = p["row"].get("market", "")
                watchlist_label = markets_registry_now.get(market_key, {}).get("label", market_key)
                rows_preview.append({
                    "Ticker": tradingview_url(p["ticker"]),
                    "Watchlist": watchlist_label,
                    "Rule": p.get("rule_name") or "(unnamed)",
                    "Conditions": describe_chain_with_values(p["row"], p["conditions"], metric_labels_alert, rule_by_id_alert),
                })
            pdf = pd.DataFrame(rows_preview)
            st.dataframe(pdf, width="stretch", column_config=LINK_COLUMN_CONFIG)

            if st.button("📤 Send this preview to Discord"):
                webhook = get_discord_webhook()
                if not webhook:
                    st.error("No Discord webhook configured yet — set one in the Discord section below first.")
                else:
                    # One table per rule (Ticker + the metrics that rule's
                    # conditions reference), not a flat per-ticker line list —
                    # same format used by the daily automated alert send.
                    rules_by_id = {r["id"]: r for r in rules}
                    by_ticker_preview = {p["ticker"]: p["row"] for p in active}
                    tickers_by_rule = {}
                    for p in active:
                        tickers_by_rule.setdefault(p["rule_id"], []).append(p["ticker"])

                    all_msgs = [f"**Alert Preview — {st.session_state.get('preview_as_of', as_of)}**"]
                    for rule_id, tickers in tickers_by_rule.items():
                        rule = rules_by_id.get(rule_id)
                        if not rule:
                            continue
                        all_msgs.extend(
                            build_discord_messages_for_rule(rule, tickers, by_ticker_preview, metric_labels_alert)
                        )

                    ok, detail = send_discord_batch(webhook, all_msgs)
                    if ok:
                        st.success(
                            f"Sent {len(active)} match(es) across {len(tickers_by_rule)} rule(s) to Discord "
                            f"({len(all_msgs)} message{'s' if len(all_msgs) != 1 else ''})."
                        )
                    else:
                        st.error(f"Failed to send — {detail}")

    # ── Weekly wrap-up ──────────────────────────────────────────────────────
    st.divider()
    st.markdown("**📅 Weekly wrap-up**")
    st.caption(
        "A Sunday digest over **all enabled alerts** (same set and numbers as the dashboard Alerts "
        "column): one table per alert, then a roll-up counting how many alerts each stock matches "
        "— the most active names first. Sent to Discord every Sunday 9:00 PM ET. "
        "Running it here is **read-only** — it never advances the Wk counters."
    )

    wrapup_eligible = eligible_rules(rules)
    if not wrapup_eligible:
        st.info("No enabled rules with conditions yet — add one above to use the weekly wrap-up.")
    else:
        # Playlist filter: scoped to this section, placed right above the button
        _wrapup_mkt_filter = st.multiselect(
            "🎵 Playlist",
            options=_alert_mkt_all_labels,
            default=_alert_mkt_all_labels,
            key="wrapup_market_filter",
            help="Select which market(s) to include in the wrap-up. Defaults to all markets.",
        )
        _wrapup_mkt_keys = (
            [_alert_mkt_label_to_key[lbl] for lbl in _wrapup_mkt_filter]
            if _wrapup_mkt_filter else market_keys_now
        )
        filtered_results_wrapup = [r for mkt in _wrapup_mkt_keys for r in per_market.get(mkt, [])]
        if not _wrapup_mkt_filter:
            st.caption("⚠ No markets selected — all markets will be used.")
        if st.button("Build wrap-up now"):
            st.session_state.wrapup_report = build_wrapup(
                rules, filtered_results_wrapup, load_wrapup_state(),
                metric_labels=metric_labels_alert,
                registry=markets_registry_now,
                as_of=as_of,
            )
            # Remember which markets were used so we can warn on stale results
            st.session_state.wrapup_market_keys = list(_wrapup_mkt_keys)

        # Outside the button branch on purpose: the report, its stale-filter notice
        # and the Send button used to sit INSIDE it, so the Send click started a rerun
        # in which "Build wrap-up now" was false, the block was skipped, and the click
        # had nothing to land on -- the button could never work. Reads the report
        # back from session_state like the Preview section does.
        report = st.session_state.get("wrapup_report")
        if report is not None:
            # Warn if the market filter changed since the last build
            _prev_wrapup_mkt_keys = st.session_state.get("wrapup_market_keys")
            if (_prev_wrapup_mkt_keys is not None
                    and sorted(_prev_wrapup_mkt_keys) != sorted(_wrapup_mkt_keys)):
                _prev_wrapup_labels = ", ".join(
                    markets_registry_now.get(k, {}).get("label", k)
                    for k in _prev_wrapup_mkt_keys
                )
                st.info(
                    f"ℹ Wrap-up below was built with: **{_prev_wrapup_labels}**. "
                    "Click **Build wrap-up now** to refresh with the current selection."
                )
            anchor = report.get("state_last_run")
            st.caption(
                f"**{_pretty_date(report['run_date'])}** · {len(report['alerts'])} alert(s) · "
                f"{report['total_stocks']} stock(s) · data as of {report.get('as_of') or as_of} · "
                + (f"Wk measured from the {_pretty_date(anchor)} run."
                   if anchor else
                   "no previous run recorded yet, so every stock reads Wk 0.")
            )
            if report["cycle_ids"]:
                cyc = [f"{rule_by_id_alert.get(rid, {}).get('name') or 'alert'} [{rid}]"
                       for rid in sorted(report["cycle_ids"])]
                st.warning(
                    f"⚠ Circular alert references detected: {', '.join(cyc)}. "
                    "Those rule references are treated as not matching."
                )

            st.markdown("  ·  ".join(
                f"**{a['num']}.** {a['name']} ({len(a['rows'])})" for a in report["alerts"]
            ))

            for a in report["alerts"]:
                st.markdown(
                    f"**{a['num']}. {a['name']}** — {a['scope_label']} · "
                    f"{len(a['rows'])} stock{'s' if len(a['rows']) != 1 else ''}"
                    + ("  🔍 scan only" if a["scan_only"] else "")
                )
                if not a["rows"]:
                    st.caption("No matches right now.")
                    continue
                # Ticker column carries a TradingView link, so the rendered
                # cell differs from the raw symbol used in the Discord table.
                adf = pd.DataFrame(
                    [[tradingview_url(r[0])] + r[1:] for r in a["rows"]],
                    columns=a["headers"],
                )
                st.dataframe(adf, width="stretch", hide_index=True,
                             column_config=LINK_COLUMN_CONFIG)

            st.markdown("**🔥 Most active stocks** — across the alerts above")
            if not report["rollup"]:
                st.caption("No stock matched any of the selected alerts.")
            else:
                rdf = pd.DataFrame([
                    {
                        "Ticker": tradingview_url(r["ticker"]),
                        "Watchlist": r["market"],
                        "# Alerts": r["count"],
                        "Alerts#": ", ".join(str(n) for n in r["alert_nums"]),
                        "Oldest Wk": r["oldest_weeks"],
                    }
                    for r in report["rollup"]
                ])
                st.dataframe(rdf, width="stretch", hide_index=True,
                             column_config=LINK_COLUMN_CONFIG)

            if st.button("📤 Send this wrap-up to Discord"):
                webhook = get_discord_webhook()
                if not webhook:
                    st.error("No Discord webhook configured yet — set one in the Discord section below.")
                else:
                    msgs = build_wrapup_messages(report)
                    ok, detail = send_discord_batch(webhook, msgs)
                    if ok:
                        st.success(f"Sent {len(msgs)} message(s) to Discord. "
                                   "Wk counters were not advanced — only the Sunday run does that.")
                    else:
                        st.error(f"Failed to send — {detail}")

    # ── Discord ───────────────────────────────────────────────────────────────
    st.divider()
    st.markdown("**Discord webhook**")
    st.caption(
        "For cloud deployment, set this as a Streamlit secret named DISCORD_WEBHOOK_URL "
        "instead of typing it here (don't commit webhook URLs to a public repo)."
    )
    current_webhook = get_discord_webhook() or ""
    # Never pre-filled: a type="password" input still sends its value to the
    # browser, so the configured webhook (from secrets) was readable in the page
    # source by anyone signed in. The field only takes a NEW URL; the test
    # button falls back to the configured one.
    if current_webhook:
        st.caption("A webhook is configured. Enter a URL below only to replace it.")
    webhook_input = st.text_input("Webhook URL", value="", type="password",
                                  placeholder="https://discord.com/api/webhooks/...")
    wc1, wc2 = st.columns(2)
    if wc1.button("Save locally"):
        if not webhook_input:
            st.error("Enter a webhook URL first.")
        else:
            save_discord_webhook_local(webhook_input)
            st.success("Saved to discord_config.json (local only, not committed to git).")
    if wc2.button("Send test message"):
        test_url = webhook_input or current_webhook
        if not test_url:
            st.error("Enter a webhook URL first.")
        else:
            ok, detail = send_discord_batch(test_url, ["✅ Test alert from your Stock Watchlist app."])
            st.success("Sent!") if ok else st.error(f"Failed to send — {detail}")

    st.divider()
    with st.expander("☁️ Push config to GitHub", expanded=False):
        gh_token, gh_repo, gh_branch = get_data_repo_config(getattr(st, "secrets", None))
        if not gh_token or not gh_repo:
            st.caption(
                "Edits made here (watchlist, custom filters, settings, alert rules) only live on "
                "this instance's disk -- they won't reach GitHub Actions (or survive a redeploy) "
                "without a data repo. Set **DATA_REPO_TOKEN** (a fine-grained PAT with Contents: read/write "
                "on the private data repo) as a secret to enable this -- see DEPLOYMENT.md. "
                "**GITHUB_TOKEN** + **GITHUB_REPO** are only for starting background jobs."
            )
        else:
            st.caption(f"Target: `{gh_repo}` @ `{gh_branch}`")
            st.caption(
                "Every edit is pushed automatically at the end of the click that made it; this "
                "button is the manual fallback. It pushes all configuration files (watchlists, "
                "filters, settings, alerts) to the private data repo as one combined commit, so a "
                "multi-file change is never half-applied. The data snapshot is "
                "included only when this app's copy is newer than GitHub's; AI "
                "results are synced per ticker by the actions that change them."
            )
            if st.button("Push to GitHub", width="stretch"):
                # Workflow-generated files are NOT pushed wholesale from this
                # container's disk. This button used to push all of
                # SYNCABLE_FILES, and a legal fast-forward commit then replaced
                # newer expert_views.json / fundamentals.json / data_snapshot.json
                # that GitHub Actions had committed since the container last
                # pulled (audit finding A03). The AI files are pushed per entry
                # by sync_ai_views_to_github. The snapshot is still offered, because
                # the Refresh Data warning tells you to retry a failed push here,
                # but only if ours is actually newer.
                targets = [fname for fname, label in SYNCABLE_FILES if fname not in WORKFLOW_GENERATED_FILES]
                try:
                    _local_stamp = (load_data_snapshot() or {}).get("generated_at")
                    _remote_stamp = (read_remote_json(gh_token, gh_repo, gh_branch, "data_snapshot.json") or {}).get("generated_at")
                    if _local_stamp and (not _remote_stamp
                                         or datetime.fromisoformat(_local_stamp) > datetime.fromisoformat(_remote_stamp)):
                        targets.append("data_snapshot.json")
                except (TypeError, ValueError):
                    pass
                ok, msg = push_all_config(gh_token, gh_repo, gh_branch, filenames=targets)
                (st.success if ok else st.error)(msg)


# Push every user-config file this run changed -- alert rules, notes and flags,
# settings, custom filters, custom columns, column layout -- as ONE commit, at the
# end of the run so a click that changes several files makes one commit, and after
# every tab so nothing written later in the run is missed. These used to reach the
# data repo only via the manual "Push to GitHub" button above: a rule added in the
# app never fired (the alert job reads the data repo), a manual flag never reached
# the Expert Take prompt, and a container rebuild lost them. See
# github_sync.unpushed_config_files for what counts as changed. A failed push
# stays pending and is retried on the next run; the sidebar says so meanwhile.
#
# Not under SKIP_GITHUB_PULL: local and AppTest runs work on local copies and
# must never write the data repo by themselves (the manual button still does).
if not os.environ.get("SKIP_GITHUB_PULL"):
    try:
        _pending_cfg = unpushed_config_files()
        _cfg_token, _cfg_repo, _cfg_branch = get_data_repo_config(st.secrets)
        if _pending_cfg and _cfg_token and _cfg_repo:
            _cfg_ok, _cfg_msg = push_all_config(_cfg_token, _cfg_repo, _cfg_branch, filenames=_pending_cfg,
                                                message=f"Update {', '.join(_pending_cfg)} via app")
            if _cfg_ok:
                st.session_state.pop("_config_push_error", None)
                st.toast(f"✓ Saved to GitHub: {', '.join(_pending_cfg)}")
            else:
                st.session_state["_config_push_error"] = (_pending_cfg, _cfg_msg)
    except Exception as _e:                                   # never break the page
        st.session_state["_config_push_error"] = (["config"], f"{type(_e).__name__}: {_e}")

# The dashboard's own Gemini calls (the Re-analyze buttons) join the shared per-key table every few minutes; a run with
# nothing counted costs a dict check.
try:
    llm_util.flush_key_usage(min_interval=300)
except Exception:
    pass

