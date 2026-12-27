"""
Background script to automatically generate AI Fundamentals for all
watchlisted tickers. Intended to run via GitHub Actions.
"""

import concurrent.futures
import os
import market_scope
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import llm_util
import news_confirm
from json_store import DataFileError
from stock_data import load_data_snapshot, load_watchlists
from fundamentals_eval import (
    load_fundamentals, save_fundamentals, generate_fundamental_view,
    _is_valid_view, _validate_sentiment, _view_age_days, SENTIMENT_STALE_DAYS,
    _search_failed_unknown, _prior_worth_keeping,
)
from news_summary import get_gemini_api_key

def _ts():
    return datetime.now(timezone.utc).strftime("%H:%M:%S")


# The gate's slot for this workflow (fundamentals.yml: slots "21"), in ET.
# checks/test_team_privacy_112226.py pins the two together.
SLOT_HOUR_ET = 21
ET = ZoneInfo("America/New_York")


def slot_start_utc(now=None):
    """The start of the slot this run works: the latest SLOT_HOUR_ET:00 ET at or
    before now, in UTC. The same rule as the slot gate's latest_slot, and as
    refresh_expert_views.slot_start_utc (copied, not imported: that module imports
    this one). A retry at 02:00 ET still belongs to last night's 21:00 slot."""
    now_et = (now or datetime.now(timezone.utc)).astimezone(ET)
    start = now_et.replace(hour=SLOT_HOUR_ET, minute=0, second=0, microsecond=0)
    if start > now_et:
        start = (now_et - timedelta(days=1)).replace(hour=SLOT_HOUR_ET, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc)


# Full runs happen on these slot weekdays only (the ET date of the 21:00 slot, Mon=0): Tuesday and
# Friday (owner, 2026-11-26: "twice a week"). The Worker still dispatches the slot every night; on any
# other night the run is a TOP-UP -- it skips every stock written since the last full slot and analyses
# only the ones that run missed (a failed search, a spent quota), so a stock Google's search model failed
# on is retried the next night as before, at a small fraction of the cost. Views are 3 days old at the
# longest before a full run and 4 before the other (Fri 21:00 -> Tue 21:00), hence SENTIMENT_STALE_DAYS 5.
FULL_RUN_WEEKDAYS = (1, 4)


def last_full_slot_start_utc(slot_start, weekdays=FULL_RUN_WEEKDAYS, hour=SLOT_HOUR_ET):
    """The start (UTC) of the latest FULL slot at or before `slot_start` (a slot_start_utc): the slot
    itself on a full weekday, else the most recent full weekday's slot at `hour` ET. A run resumes by
    skipping what was written since that moment, so on a full night it works the whole list (minus what
    an earlier try of the same slot finished) and on any other night only what the last full run missed.
    Built from the ET calendar date, so the clock changes cannot move it. Shared with
    refresh_expert_views (weekdays and hour passed in)."""
    day = slot_start.astimezone(ET).date()
    for back in range(7):
        d = day - timedelta(days=back)
        if d.weekday() in weekdays:
            return datetime(d.year, d.month, d.day, hour, tzinfo=ET).astimezone(timezone.utc)
    return slot_start


def written_since(view, since_utc):
    """True for a VALID view whose as_of (UTC, "YYYY-MM-DD HH:MM") is at or after
    `since_utc`. A failure stub (_unknown_fallback, model_used "Error") is never
    "done", and neither is an Unknown that exists only because the news search
    failed (_search_failed_unknown): the FailureFuse counts that as a failed
    call, so the retry after a spent quota must try the stock again."""
    if not _is_valid_view(view) or _search_failed_unknown(view):
        return False
    try:
        ts = datetime.fromisoformat(str(view.get("as_of", "")).replace(" ", "T", 1))
    except ValueError:
        return False
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts >= since_utc

def _unknown_fallback(reason):
    """Full-schema Unknown view for failures/stale keep-prior cases.

    Always writes every schema key so the UI never renders a tooltip of
    missing/N/A fields for a bare {sentiment, reasoning} dict.
    """
    # Every schema key, genuinely. This used to omit seven of them
    # (earnings_report_date, eps_value, guidance_change, analyst_action,
    # news_used, quarter_verified, real_earnings_date) despite the docstring
    # above -- which silently dropped _has_hard_evidence onto its legacy
    # free-text branch, since that branch is selected by testing whether the
    # structured keys are PRESENT.
    return {
        "earnings_summary": "N/A",
        "future_guidance": "N/A",
        "analyst_coverage": "N/A",
        "earnings_report_date": None,
        "eps_value": None,
        "guidance_change": None,
        "analyst_action": None,
        "outlook_tone": None,
        "outlook_quote": None,
        "analyst_firm": None,
        "profit_metric": None,
        "profit_yoy_pct": None,
        "revenue_yoy_pct": None,
        "results_vs_estimate": None,
        "guidance_vs_consensus": None,
        "guidance_consensus_quote": None,
        "sentiment": "Unknown",
        "reasoning": f"Analysis unavailable -- {reason}",
        "targeted_retry": None,
        "as_of": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "news_used": "",
        "news_source": "⚪ No Source",
        "model_used": "Error",
        "quarter_verified": True,
        "real_earnings_date": None,
        "guard_flag": "NO_DATA",
    }

def _apply_result(fundamentals, tk, view, old_view, elapsed):
    """Decide what to persist for one ticker. Returns (failed_inc, detail).

    - Fresh valid view (incl. "Unknown"): apply deterministic guard, write it --
      EXCEPT an Unknown that exists only because the search failed, over a
      prior that is still fresh: keep the prior (see below).
    - Failed generation with fresh prior: keep prior (bounded by staleness).
    - Failed generation with stale prior: overwrite with honest Unknown.
    - Failed generation with no usable prior: write full-schema Unknown.
    """
    if _is_valid_view(view) and _search_failed_unknown(view) and _prior_worth_keeping(old_view):
        # The retry pass runs generate_fundamental_view(is_retry=True), which
        # settles for "No recent fundamental news found." / "No Source" when
        # the search ladder is exhausted instead of raising the requeue signal.
        # The model then answers Unknown -- a VALID view -- and this function
        # used to write it over a fresh Positive/Negative. The retry queue only
        # covers a first-pass TimeoutError; the retry pass, and a first pass
        # whose search raised anything else, land here. Same guard as
        # fundamentals_eval.analyze_single_ticker_sentiment.
        return 1, f"FAILED ({elapsed:.1f}s): news search failed, keeping prior result"
    if _is_valid_view(view):
        # Record what the guard thinks, but do NOT overwrite the model's own
        # verdict on disk. This used to do
        #     view["sentiment"] = "Neutral" if flag == "PARTIAL" else "Unknown"
        # which was both redundant and lossy: app.py re-runs _validate_sentiment
        # at every render site, so the display was already guarded, while the
        # raw Positive/Negative was destroyed in the file. That is why fixing
        # _check_quarter_freshness alone repaired nothing already written --
        # there was no verdict left to recover.
        #
        # It also broke PARTIAL specifically: once "Neutral" was persisted, the
        # next _validate_sentiment saw Neutral, skipped the hard-evidence check
        # and returned no flag, so sentiment_flag_note rendered nothing and the
        # user saw a bare Neutral with no explanation of the downgrade.
        guarded, flag = _validate_sentiment(view)
        view["guard_flag"] = flag or None
        fundamentals[tk] = view
        shown = f"{view.get('sentiment')} -> {guarded} ({flag})" if flag else view.get("sentiment")
        return 0, f"OK ({elapsed:.1f}s) sentiment={shown}"
    if _is_valid_view(old_view):
        age = _view_age_days(old_view)
        if age is not None and age > SENTIMENT_STALE_DAYS:
            fundamentals[tk] = _unknown_fallback(f"previous view is {age:.1f} days old")
            return 1, f"FAILED ({elapsed:.1f}s); prior stale ({age:.1f}d) -> wrote Unknown"
        return 0, f"FAILED ({elapsed:.1f}s), keeping prior result"
    reason = str(view.get("reasoning", view.get("sentiment", "no valid result")))[:160]
    fundamentals[tk] = _unknown_fallback(reason)
    return 1, f"FAILED ({elapsed:.1f}s): {view.get('sentiment')} -> wrote Unknown"

def _prune_orphans(store, watchlists, label):
    """Drop entries for tickers that are no longer in any watchlist.

    Nothing ever removed these, so they sat in the file forever, never
    refreshed, ageing past the staleness threshold -- fundamentals.json carried
    four (one of them a .BO ghost of a ticker since re-added as .NS) and they
    were precisely the entries exceeding it.
    """
    live = {t for tks in watchlists.values() for t in tks}
    orphans = [t for t in store if t not in live]
    for t in orphans:
        del store[t]
    if orphans:
        # A count, never the names: an orphan is by definition in no watchlist,
        # so log_redact.py (whose ticker list starts from the watchlists) could
        # not mask it, and this line published former holdings in the public
        # Actions log (until 2026-11-22).
        print(f"[{_ts()}] Pruned {len(orphans)} {label} orphan(s) no longer in any watchlist")
    return len(orphans)


# How many tickers are analysed at once. Each ticker is a blocking chain of
# grounded search + reasoning calls, so this job is IO-bound, not CPU-bound: the
# 2026-09-18 03:55 run took 353 of its 360-minute cap and 136 of those minutes
# were spent waiting on calls that never answered. Three workers cut the wall
# clock to roughly a third, ~120-150 minutes.
#
# The thing to watch when changing this is request pressure, not CPU: each worker
# holds a grounded-search call open, and those models already return 500s and
# 503 "high demand" under ordinary load, so more concurrency is how slowness
# becomes failure. The evidence is the [key rotation] line at the end of each run
# (per-key calls, failures and rate) plus any "hit a quota/rate limit" line. If
# either worsens, come back down -- the failures are model-side, not per-key, so
# adding a fourth API key would not buy headroom here.
MAX_CONCURRENT_TICKERS = 3

# Pause after each ticker, per worker. Named because the two used to be bare
# literals and were easy to misread: the main loop has always been the small one.
TICKER_PAUSE_SECONDS = 2
RETRY_PAUSE_SECONDS = 5


def main():
    # Read before anything else: a time it cannot read must stop the run here.
    missed_since = llm_util.missed_since()
    api_key = get_gemini_api_key()
    if not api_key:
        print("Error: GEMINI_API_KEY not found. Skipping fundamentals refresh.")
        return

    client = llm_util.make_client(api_key)
    
    snapshot = load_data_snapshot()
    if not snapshot or "per_market" not in snapshot:
        print("Error: Invalid or missing data_snapshot.json.")
        return

    watchlists = load_watchlists()
    # A corrupt store stops the run instead of rebuilding it from empty. This
    # script rewrites the whole file from what it loaded, and commit-data
    # (if: always()) would push that -- so exiting 1 and letting the slot gate
    # retry the slot is the only safe answer. Same choice alert_check.py makes
    # for a partial universe.
    try:
        fundamentals = load_fundamentals()
    except DataFileError as e:
        print(f"::error::{e}")
        sys.exit(1)
    _prune_orphans(fundamentals, watchlists, "fundamentals")

    # REFRESH_MARKETS scopes the run to specific watchlists -- set by the
    # dashboard's per-tab "Re-analyze All" button (see the workflow's
    # `markets` input). Blank/absent means every watchlist, which is what
    # the nightly schedule always gets. The app sends watchlist POSITIONS, not
    # keys (market_scope.py: step env is printed in the public log).
    only_markets = market_scope.from_env(list(watchlists))
    limit = llm_util.refresh_limit()
    # The dashboard's "Retry Pending" (owner, 2026-11-08): only the tickers whose
    # stored view is not valid -- the same test as the button's count
    # (fundamentals_eval._is_valid_view), so the run does what the button said.
    pending_only = llm_util.pending_only()
    print(f"[{_ts()}] Scope: {', '.join(sorted(only_markets)) if only_markets else 'all watchlists'}"
          + (f", first {limit} ticker(s) only" if limit else "")
          + (", pending tickers only" if pending_only else ""))
    # Resume (owner's review, 2026-11-22; Expert Take has done this since
    # 2026-10-23): a SCHEDULED run of the full scope skips tickers whose view was
    # already written after tonight's 9 PM ET slot. The Worker re-dispatches the
    # slot hourly while its work job has not succeeded, and a run the FailureFuse
    # stopped (spent quota) exits 1 -- so every retry redid all ~136 stocks from
    # the first, spending the quota that tripped the fuse again. A manual,
    # scoped, limited or pending-only run still does what it was asked.
    resume_since, done_when = None, ""
    scheduled_run = (os.environ.get("GITHUB_EVENT_NAME") == "schedule"
                     or os.environ.get("SCHEDULED_DISPATCH", "").strip().lower() == "true")
    if missed_since is not None:
        # Redo what an earlier run missed (llm_util.missed_since): the same skip, from that run's start.
        resume_since, done_when = missed_since, f"since {missed_since:%Y-%m-%d %H:%M} UTC"
        print(f"[{_ts()}] Redo: only the stocks with nothing written {done_when}")
    elif scheduled_run and not only_markets and not limit and not pending_only:
        slot = slot_start_utc()
        resume_since = last_full_slot_start_utc(slot)
        full_run = resume_since == slot
        done_when = "this slot" if full_run else "since the last full run"
        if full_run:
            print(f"[{_ts()}] Resume: skipping views already written since {resume_since:%Y-%m-%d %H:%M} UTC (this slot)")
        else:
            print(f"[{_ts()}] Top-up night (full runs are Tuesday and Friday): skipping views written since the last full "
                  f"run, {resume_since:%Y-%m-%d %H:%M} UTC")

    # A ticker in several watchlists is one analysis, not several. The store is
    # keyed by bare ticker, so the extra runs were pure waste that overwrote
    # each other -- 110 slots for 105 unique tickers today (one x3,
    # three x2), i.e. 5 redundant search+reasoning pairs a night.
    seen = set()

    # The plan is built BEFORE any worker starts, serially and in registry order,
    # so REFRESH_LIMIT picks the same first N tickers it always did and the
    # already-analysed/no-row skips stay deterministic. Only the analysis itself
    # is concurrent.
    plan = []
    resumed = 0
    for market, mkt_tickers in watchlists.items():
        if limit and len(plan) >= limit:
            break
        if only_markets and market not in only_markets:
            continue
        if market not in snapshot["per_market"]:
            continue

        print(f"\n[{_ts()}] === {market} Watchlist ({len(mkt_tickers)} tickers) ===")
        results = snapshot["per_market"][market]

        for idx, tk in enumerate(mkt_tickers):
            if limit and len(plan) >= limit:
                break
            if tk in seen:
                # "queued", not "analyzed": the plan is built before any worker
                # starts, so at this point nothing has been analysed yet. It said
                # "already analyzed" when the loop was serial and decided
                # skip-or-analyse one ticker at a time, which was true then.
                print(f"[{_ts()}] [{market}] [{idx+1}/{len(mkt_tickers)}] {tk} - SKIP (already queued this run)")
                continue
            seen.add(tk)
            row = next((r for r in results if r["ticker"] == tk), None)
            if not row:
                print(f"[{_ts()}] [{market}] [{idx+1}/{len(mkt_tickers)}] {tk} - SKIP (no data in snapshot)")
                continue
            if pending_only and _is_valid_view(fundamentals.get(tk)):
                print(f"[{_ts()}] [{market}] [{idx+1}/{len(mkt_tickers)}] {tk} - SKIP (not pending)")
                continue
            view = fundamentals.get(tk)
            # A redo asked for by hand also takes a stock whose main search failed and only the narrower follow-up
            # worked ("No Source + targeted"): it has the quarter's numbers at best, no guidance or broker action.
            partial = missed_since is not None and "No Source" in str((view or {}).get("news_source") or "")
            if resume_since is not None and written_since(view, resume_since) and not partial:
                print(f"[{_ts()}] [{market}] [{idx+1}/{len(mkt_tickers)}] {tk} - SKIP (already analysed)")
                resumed += 1
                continue
            plan.append((market, idx, len(mkt_tickers), tk, row))

    if resumed:
        print(f"[{_ts()}] Resume: {resumed} ticker(s) already done {done_when}; {len(plan)} to analyse")

    store_lock = threading.Lock()
    counters = {"processed": 0, "failed": 0, "retried": 0}
    # What each planned ticker held before the run, to count at the end how many
    # were left with it (llm_util.kept_previous).
    held_before = {entry[3]: fundamentals.get(entry[3]) for entry in plan}

    fuse = llm_util.FailureFuse()

    def _analyse(entry, is_retry=False):
        """One ticker, start to stored result. Runs on a worker thread.

        Every mutation of `fundamentals` and every save happens under
        store_lock: save_fundamentals rewrites the whole file, so two threads
        saving at once could interleave into a torn write, and the store is also
        the thing commit-data pushes. The Gemini calls -- the slow part -- are
        outside the lock, which is the entire point.
        """
        market, idx, total, tk, row = entry
        if fuse.tripped:
            return None  # after a run of failures: keep this ticker's previous view
        tag = f"[RETRY]" if is_retry else f"[{market}] [{idx+1}/{total}]"
        company_name = row.get("company_name", tk)
        old_view = fundamentals.get(tk)
        if not is_retry:
            print(f"[{_ts()}] {tag} {tk} ({company_name}) - starting...")
        else:
            print(f"[{_ts()}] {tag} {tk} - starting...")

        requeue = None
        try:
            t0 = time.time()
            view = generate_fundamental_view(client, row, is_retry=is_retry)
            elapsed = time.time() - t0
            with store_lock:
                failed_inc, detail = _apply_result(fundamentals, tk, view, old_view, elapsed)
                counters["failed"] += failed_inc
                save_fundamentals(fundamentals)
            # The CALL failed, whether or not a fresh prior was kept (which
            # _apply_result does not count as a failure).
            fuse.record(not _is_valid_view(view) or _search_failed_unknown(view))
            print(f"[{_ts()}] {tag} {tk} - {detail}")
        except TimeoutError as e:
            # First pass: fetch_fundamental_news raises this so the ticker can be
            # tried again later. On the retry pass is_retry=True makes an exhausted
            # search settle for "no news" instead of raising, so a TimeoutError there
            # is a model call that timed out twice: a failure, as Expert Take counts
            # it. It used to be requeued onto a queue nothing read (2026-12-18).
            if is_retry:
                print(f"[{_ts()}] {tag} {tk} - TIMEOUT again: {e}")
                with store_lock:
                    counters["failed"] += 1
            else:
                print(f"[{_ts()}] {tag} {tk} - TIMEOUT: {e}. Added to retry queue.")
                requeue = entry
            fuse.record(True)
        except Exception as e:
            print(f"[{_ts()}] {tag} {tk} - ERROR: {e}")
            fuse.record(True)
            age = _view_age_days(old_view)
            with store_lock:
                if _is_valid_view(old_view) and (age is None or age <= SENTIMENT_STALE_DAYS):
                    pass  # keep prior fresh result
                else:
                    reason = str(e)
                    if _is_valid_view(old_view):
                        reason = f"previous view is {age:.1f} days old; {reason}"
                    fundamentals[tk] = _unknown_fallback(reason)
                counters["failed"] += 1
                save_fundamentals(fundamentals)
        with store_lock:
            counters["processed"] += 1
            counters["retried"] += is_retry
        time.sleep(RETRY_PAUSE_SECONDS if is_retry else TICKER_PAUSE_SECONDS)
        return requeue

    def _run_all(entries, is_retry=False):
        """`entries` through the pool, returning whatever asked to be requeued.

        A ThreadPoolExecutor is safe here even though llm_util avoids one: the
        hang it warns about came from shutdown(wait=False) abandoning a worker.
        These workers always finish, because every Gemini call inside them is
        bounded by llm_util.call_with_timeout, and `with` joins them all.
        """
        if not entries:
            return []
        with concurrent.futures.ThreadPoolExecutor(max_workers=MAX_CONCURRENT_TICKERS) as pool:
            return [r for r in pool.map(lambda e: _analyse(e, is_retry), entries) if r]

    retry_queue = _run_all(plan)

    if retry_queue and not fuse.tripped:
        print(f"\n[{_ts()}] === Retrying {len(retry_queue)} timed-out stocks ===")
        _run_all(retry_queue, is_retry=True)

    # The second question once more, for every broker change in scope still without an answer.
    unconfirmed = news_confirm.sweep(client, fundamentals, seen, snapshot, news_confirm.open_analyst, news_confirm.check_analyst,
                                     save_fundamentals, store_lock, fuse, MAX_CONCURRENT_TICKERS)

    # Timeouts the retry pass never reached (the fuse tripped first) count as failures,
    # as Expert Take counts them (2026-12-18).
    not_started, not_retried = llm_util.unfinished(len(plan), counters["processed"], counters["retried"],
                                                   len(retry_queue))
    counters["failed"] += not_retried

    print(f"\n[{_ts()}] Fundamentals refresh complete.")
    print(f"Processed: {counters['processed']} ({counters['retried']} of them retries)")
    if not_retried:
        print(f"Not retried (the run stopped early): {not_retried} timed-out stock(s), counted as failures.")
    if not_started:
        print(f"Not started (the run stopped early): {not_started} stock(s), left as they were.")
    print(f"Failed: {counters['failed']}")
    # One annotation when some stocks kept last night's view: the run is green
    # either way, and the per-stock lines are easy to miss (owner, 2026-11-16).
    leftover = llm_util.leftover_warning(
        "Sentiment", len(plan), llm_util.kept_previous(fundamentals, held_before),
        missing=llm_util.still_missing(fundamentals, held_before, _is_valid_view), unconfirmed=unconfirmed)
    if leftover:
        print(leftover)
    # Per-key calls and failures, worst key first -- see usage_summary.
    llm_util.log_key_usage(client)
    fuse.exit_if_tripped()

if __name__ == "__main__":
    main()
