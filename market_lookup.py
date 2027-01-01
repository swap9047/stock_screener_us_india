"""One lookup for every live caller -- the research library's Q&A (api/market.py) and Claude chat's
connector (api/mcp.py): a company name or ticker in, the screener's numbers out.

  1. Find the ticker: a ticker the database knows (a bare symbol tried as .NS, .BO, then as typed);
     a name decision the library made (kg_aliases); a listing with the same name (the library's
     match_key); the only company whose name starts with it; the clearly closest listing name; else
     Yahoo's own symbol search -- so a company the library never discussed still resolves.
     A suffix is taken as typed (ACME.NS, ACME.BO) and a bare six-digit number is a BSE scrip code.
  2. Use the stored row (kg_market) while it is younger than STALE_HOURS; otherwise compute it now
     with market_api.compute_rows and the screener's saved calc settings (kg_market_meta, written
     by publish_market.py), so a live number matches the dashboard's, and store it. A BSE scrip
     code is priced under Yahoo's SYMBOL.BO, and an NSE listing too new for the indicators under
     the same symbol on BSE (compute_priced).

The database is optional: without MARKET_DB_URL the lookup still answers, from Yahoo alone with the
default settings, and stores nothing. Every database call goes through MarketDB, so the checks can
replace it with an in-memory fake.
"""

import json
import os
import re
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import market_api
import stock_data
from conviction import conviction_for_row
from stage_analysis import live_target_upside

# A stored row older than this is computed again. The screener republishes its own tickers every
# ~30 minutes in market hours and the library's hourly, so in practice only rows nobody
# refreshed (an earlier live lookup, a weekend) are recomputed.
STALE_HOURS = 20
# A row whose prices end before its exchange's last completed session is recomputed sooner: once it
# is this old. Yahoo publishes some days' daily bars hours late, and a row computed in that gap used
# to be served for STALE_HOURS (a 21 Oct close given at 01:40 UTC on the 23rd). An hour, so a stock
# Yahoo still hasn't filled (or an exchange holiday) costs at most one recompute an hour.
BEHIND_RECHECK_MINUTES = 60
MAX_QUERIES = 5
# A misspelt name is matched to the closest listing (pg_trgm similarity of match_keys) only when it
# scores at least SIMILAR_MIN and leads every other company by SIMILAR_LEAD; otherwise Yahoo's
# search decides, and the answer says the company was matched by name.
SIMILAR_MIN = 0.7
SIMILAR_LEAD = 0.1
TICKER_RE = re.compile(r"^[A-Z0-9&\-]{1,15}(\.(NS|BO))?$")
BSE_CODE_RE = re.compile(r"^\d{6}\.BO$")
# Yahoo's company-details request (yf.Ticker.info: the name, valuation, ROE, the quarter's growth)
# fails on its own now and then -- throttled, or a stale crumb -- while the price download works, and
# fetch_snapshot then returns the row with the bare symbol as its name and those fields blank. One
# library run on GitHub stored 82 of 83 rows that way. Such tickers are computed once more after
# DETAILS_RETRY_WAIT_S; what is still blank is filled from the stored row (keep_previous).
DETAILS_RETRY_WAIT_S = 5
# The fields that request supplies, and the ones the annual/quarterly statements supply (each
# statement is fetched separately, so any of these can come back blank while the rest is fine).
INFO_FIELDS = ("trailing_pe", "forward_pe", "pb_ratio", "ev_ebitda", "p_cashflow", "roe",
               "qtr_profit_growth", "qtr_revenue_growth", "reported_qtr", "shares_outstanding")
STATEMENT_FIELDS = ("roce", "cfo_op_5yr", "qtr_eps_growth", "qtr_eps_growth_basis")
# Qtr EPS Growth % and its basis come from the quarterly income statement: when that statement came back
# (the row's eps_history_loaded), a blank is the answer -- no comparable year-ago quarter and no profit growth
# to stand in -- and is not filled from the stored row, which until 2026-11-09 could be a 15-month change shown
# as a year's (stock_data.quarterly_eps_growth).
EPS_FIELDS = ("qtr_eps_growth", "qtr_eps_growth_basis")
# Stage Analysis: uploaded weekly in the dashboard, never computed here, so a live recompute of a
# screener ticker (a stored row past STALE_HOURS) keeps the stored values instead of blanking them.
STAGE_FIELDS = tuple(f for f, *_ in market_api.METRIC_GROUPS["stage"][1])
# The owner's thesis (2026-12-20): hand-written in the dashboard, never computed here; kept like the Stage.
THESIS_FIELDS = tuple(f for f, *_ in market_api.METRIC_GROUPS["thesis"][1])
# kg_market_meta key of {library ticker: Yahoo symbol} for BSE listings (see price_symbols).
SYMBOLS_KEY = "yahoo_symbols"
_EXCHANGE_RANK = {"NSE": 0, "BSE": 1}
# Yahoo's exchange codes for the listings the screener computes (India, then the US venues).
_YAHOO_EXCHANGES = ("NSI", "BSE", "NMS", "NYQ", "NGM", "NCM", "ASE", "PCX", "BTS")


class MarketDB:
    """The few queries the lookup needs, as the market_writer role (it may read the listings and the
    name decisions, and read and write the kg_market tables -- nothing else)."""

    def __init__(self, conn):
        self.conn = conn

    @classmethod
    def from_env(cls):
        """(MarketDB or None, error): None without MARKET_DB_URL; error names a failed connection's
        class only, since the driver's message can quote the host."""
        url = os.environ.get("MARKET_DB_URL", "").strip()
        if not url:
            return None, ""
        try:
            import psycopg
            return cls(psycopg.connect(url, autocommit=True, prepare_threshold=None, connect_timeout=10)), ""
        except Exception as e:
            return None, f"database unavailable ({type(e).__name__})"

    def close(self):
        try:
            self.conn.close()
        except Exception:
            pass

    def _all(self, sql, params=()):
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]

    def add_key_usage(self, rows):
        """Add Gemini call counts to kg_key_usage: rows of (day, key_id, model, calls). INCREMENTS the stored count, since
        the transcription app and every job add to the same row. Rows go in key order so two writers never wait on each
        other in a cycle. Returns how many rows were added."""
        totals = {}
        for day, key_id, model, calls in rows:
            try:
                calls = int(calls)
            except (TypeError, ValueError):
                continue
            if calls > 0:
                entry = (str(day), str(key_id), str(model))
                totals[entry] = totals.get(entry, 0) + calls
        if not totals:
            return 0
        now = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
        batch = [(d, k, m, n, now) for (d, k, m), n in sorted(totals.items())]
        with self.conn.transaction():
            with self.conn.cursor() as cur:
                cur.executemany(
                    "INSERT INTO kg_key_usage (day, key_id, model, calls, updated_at) VALUES (%s, %s, %s, %s, %s) "
                    "ON CONFLICT (day, key_id, model) DO UPDATE SET calls = kg_key_usage.calls + EXCLUDED.calls, "
                    "updated_at = EXCLUDED.updated_at", batch)
        return len(batch)

    def key_usage(self, day):
        """[{key_id, model, calls}] for one quota day, by key then model."""
        return self._all("SELECT key_id, model, calls FROM kg_key_usage WHERE day = %s ORDER BY key_id, model", (day,))

    def known_tickers(self, tickers):
        rows = self._all("SELECT ticker FROM kg_market WHERE ticker = ANY(%s) "
                         "UNION SELECT ticker FROM kg_companies WHERE ticker = ANY(%s)", (tickers, tickers))
        return {r["ticker"] for r in rows}

    def held_tickers(self, tickers):
        """The tickers among `tickers` that one of the screener's watchlists holds (kg_watchlist_members)."""
        rows = self._all("SELECT DISTINCT ticker FROM kg_watchlist_members WHERE ticker = ANY(%s)", (list(tickers),))
        return {r["ticker"] for r in rows}

    def alias_ticker(self, key):
        """The ticker the library decided for a spoken name (kg_aliases, keyed by match_key)."""
        rows = self._all("SELECT ticker FROM kg_aliases WHERE alias_key = %s AND ticker IS NOT NULL "
                         "AND status IN ('approved', 'auto') LIMIT 1", (key,))
        return rows[0]["ticker"] if rows else None

    def listings_exact(self, key):
        """[{ticker, name, exchange, match_key}] whose match_key is the key ("Zed Labs" -> every Zed Laboratories listing)."""
        return self._all("SELECT ticker, name, exchange, match_key FROM kg_companies WHERE match_key = %s", (key,))

    def listings_starting(self, key):
        """[{ticker, name, exchange, match_key}] whose match_key starts with the key, at most 20 (a unique prefix:
        "Syncorex" -> Syncorex International)."""
        return self._all("SELECT ticker, name, exchange, match_key FROM kg_companies WHERE match_key LIKE %s LIMIT 20",
                         (_like_prefix(key),))

    def listings_similar(self, key):
        """[{ticker, name, exchange, match_key, score}] closest by trigram similarity (pg_trgm, as the library's own
        resolution scores names), best first."""
        return self._all("SELECT ticker, name, exchange, match_key, similarity(match_key, %s) AS score FROM kg_companies "
                         "WHERE match_key %% %s AND similarity(match_key, %s) >= 0.45 ORDER BY score DESC LIMIT 3",
                         (key, key, key))

    def rows(self, tickers):
        out = {}
        for r in self._all("SELECT * FROM kg_market WHERE ticker = ANY(%s)", (tickers,)):
            for k in ("metrics", "ai"):
                if isinstance(r.get(k), str):
                    r[k] = json.loads(r[k] or "{}")
            out[r["ticker"]] = r
        return out

    def listings_by_ticker(self, tickers):
        """{ticker: {name, isin}} for listings the library holds."""
        return {r["ticker"]: r for r in self._all("SELECT ticker, name, isin FROM kg_companies WHERE ticker = ANY(%s)", (tickers,))}

    def yahoo_symbols(self):
        rows = self._all("SELECT value FROM kg_market_meta WHERE key = %s", (SYMBOLS_KEY,))
        try:
            return json.loads(rows[0]["value"]) if rows else {}
        except (TypeError, ValueError):
            return {}

    def save_yahoo_symbols(self, found):
        """Add found {listing ticker: Yahoo symbol} pairs to the stored map (one row, merged as JSON)."""
        with self.conn.cursor() as cur:
            cur.execute("INSERT INTO kg_market_meta (key, value) VALUES (%s, %s) ON CONFLICT (key) DO UPDATE SET "
                        "value = (COALESCE(NULLIF(kg_market_meta.value, ''), '{}')::jsonb || excluded.value::jsonb)::text",
                        (SYMBOLS_KEY, json.dumps(found)))

    def meta(self, key):
        """One stored value as text, or None (page_copy's copy of the Scan matrix page)."""
        rows = self._all("SELECT value FROM kg_market_meta WHERE key = %s", (key,))
        return rows[0]["value"] if rows else None

    def save_meta(self, key, value):
        """Store one value, replacing what was there."""
        with self.conn.cursor() as cur:
            cur.execute("INSERT INTO kg_market_meta (key, value) VALUES (%s, %s) "
                        "ON CONFLICT (key) DO UPDATE SET value = excluded.value", (key, value))

    # The screener's lists (publish_market.py watchlists): read by market_lists for Claude chat's connector.
    def watchlists(self):
        return self._all("SELECT name, label, kind, benchmark, members, ord FROM kg_watchlists ORDER BY ord, name")

    def watchlist_members(self, name):
        return [r["ticker"] for r in self._all("SELECT ticker FROM kg_watchlist_members WHERE name = %s ORDER BY ticker", (name,))]

    def breadth_series(self):
        rows = self._all("SELECT series, label, kind, latest, as_of FROM kg_breadth_series ORDER BY kind, series")
        for r in rows:
            if isinstance(r.get("latest"), str):
                r["latest"] = json.loads(r["latest"] or "{}")
        return rows

    def breadth_points(self, series, since):
        # Every column: the drawdown ones (2026-10-30) exist only once they are added to the table by hand
        # (docs/kg_breadth_drawdown.sql), and naming them before then would fail the whole call.
        return self._all("SELECT * FROM kg_breadth WHERE series = %s AND date >= %s ORDER BY date", (series, since))

    def quarterly_results(self):
        """The News tab's quarterly results medians (publish_market.quarterly_records), or {}."""
        rows = self._all("SELECT value FROM kg_market_meta WHERE key = 'quarterly_results'")
        try:
            value = json.loads(rows[0]["value"]) if rows else {}
        except (TypeError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def market_read(self):
        """The News tab's market reads (publish_market.reads_payload), or {}."""
        rows = self._all("SELECT value FROM kg_market_meta WHERE key = 'market_read'")
        try:
            value = json.loads(rows[0]["value"]) if rows else {}
        except (TypeError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def prices(self, tickers, since):
        """{ticker: [(date, close)]} oldest first."""
        out = {}
        for r in self._all("SELECT ticker, date, close FROM kg_prices WHERE ticker = ANY(%s) AND date >= %s "
                           "ORDER BY ticker, date", (list(tickers), since)):
            out.setdefault(r["ticker"], []).append((r["date"], r["close"]))
        return out

    def calc_settings(self):
        rows = self._all("SELECT value FROM kg_market_meta WHERE key = 'calc_settings'")
        try:
            return json.loads(rows[0]["value"]) if rows else {}
        except (TypeError, ValueError):
            return {}

    def save(self, records):
        """Store live records. A row the screener or the library job owns keeps its source (they
        refresh it again) and its AI write-ups when the live record has none."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO kg_market (ticker, company_name, exchange, currency, source, data_end, as_of, metrics, ai, updated_at) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, %s) ON CONFLICT (ticker) DO UPDATE SET "
                "company_name = excluded.company_name, exchange = excluded.exchange, currency = excluded.currency, "
                "source = CASE WHEN kg_market.source IN ('screener', 'library') THEN kg_market.source ELSE excluded.source END, "
                "data_end = excluded.data_end, as_of = excluded.as_of, metrics = excluded.metrics, "
                "ai = CASE WHEN excluded.ai = '{}'::jsonb THEN kg_market.ai ELSE excluded.ai END, updated_at = excluded.updated_at",
                [(r["ticker"], r["company_name"], r["exchange"], r["currency"], r["source"], r["data_end"], r["as_of"],
                  json.dumps(r["metrics"]), json.dumps(r["ai"]), now) for r in records])


def _like_prefix(text):
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


# The research library's match_key (knowledge_store.match_key), which keys kg_companies.match_key and
# kg_aliases.alias_key: folded, legal words dropped, "labs" read as "laboratories", "&" as "and",
# letters and digits only. "Zed Labs Limited" == "Zed Labs" == "zed laboratories". Kept in
# step with that function, or a name the library resolves would miss here.
_LEGAL_WORDS = r"\b(?:the|ltd|limited|inc|incorporated|corp|corporation|plc|co|llc|lp|nv|sa|ag|se|holdings?)\b"


def match_key(name):
    t = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode()
    t = t.lower().replace("'", "").replace("\u2019", "").replace("&", " and ")
    t = re.sub(_LEGAL_WORDS, " ", t)
    t = re.sub(r"\blabs?\b", "laboratories", t)
    return re.sub(r"[^0-9a-z]", "", t)


def _best_listing(rows):
    """The ticker of one company's listings, NSE first, then BSE, then US."""
    return sorted(rows, key=lambda r: (_EXCHANGE_RANK.get(r.get("exchange"), 2), r["ticker"]))[0]["ticker"]


def yahoo_search(text):
    """Yahoo's symbol search: its quotes ([{symbol, exchange, quoteType, ...}]), [] when it fails."""
    try:
        import yfinance as yf
        return yf.Search(text, max_results=8).quotes or []
    except Exception:
        return []


def yahoo_symbol(name, search=yahoo_search):
    """The first equity Yahoo's search finds for a name, on an exchange the screener computes; Indian
    listings first (the library is mostly NSE/BSE). None when Yahoo finds none or fails."""
    equities = [q for q in search(name) if q.get("quoteType") == "EQUITY" and q.get("exchange") in _YAHOO_EXCHANGES
                and q.get("symbol")]
    if not equities:
        return None
    return sorted(equities, key=lambda q: _YAHOO_EXCHANGES.index(q["exchange"]))[0]["symbol"]


def yahoo_bse_symbol(isin, name, search=yahoo_search):
    """Yahoo's "SYMBOL.BO" for a BSE listing: searched by its ISIN (exact), or by name only when the
    listing has no ISIN. None when Yahoo has no BSE equity for it."""
    for text in ([isin] if isin else [name] if name else []):
        for q in search(text):
            symbol = str(q.get("symbol") or "")
            if q.get("quoteType") == "EQUITY" and q.get("exchange") == "BSE" and symbol.endswith(".BO") \
                    and not BSE_CODE_RE.match(symbol):
                return symbol
    return None


def price_symbols(db, tickers, search=yahoo_search):
    """{ticker: the Yahoo symbol to price it with}. Yahoo prices a BSE stock under its trading symbol
    ("ACME.BO") and has nothing under its numeric scrip code, but the research library's BSE listings
    come from BSE's own file as "<scrip code>.BO". Such a ticker keeps its code as its key everywhere
    (the library's views, kg_market) and is priced under the symbol Yahoo's search gives for its ISIN,
    looked up once and remembered in kg_market_meta. Every other ticker is priced as it is."""
    out = {t: t for t in tickers}
    codes = [t for t in tickers if BSE_CODE_RE.match(t)]
    if not codes:
        return out
    known = {}
    if db is not None:
        try:
            known = db.yahoo_symbols()
        except Exception:
            known = {}
    todo = [t for t in codes if not known.get(t)]
    if todo:
        try:
            listings = db.listings_by_ticker(todo) if db is not None else {}
        except Exception:
            listings = {}
        found = {}
        for t in todo:
            listing = listings.get(t) or {}
            symbol = yahoo_bse_symbol(listing.get("isin"), listing.get("name"), search)
            if symbol:
                found[t] = symbol
        if found and db is not None:
            try:
                db.save_yahoo_symbols(found)
            except Exception:
                pass
        known = {**known, **found}
    out.update({t: known[t] for t in codes if known.get(t)})
    return out


def details_failed(row):
    """True when Yahoo's company-details request failed for a computed row: fetch_snapshot then names
    the company by its bare symbol."""
    return str(row.get("company_name") or "").strip() in ("", str(row.get("ticker") or ""))


def compute_priced(tickers, settings, db=None, compute=None, search=yahoo_search, details_retry_wait="default",
                   **compute_kw):
    """{ticker: row} computed for the asked tickers, each priced under the symbol Yahoo knows
    (price_symbols). A row carries "priced_as", the symbol its numbers came from; its own "ticker" is
    that symbol, so public_record names the exchange the prices are really from. A row whose company
    details failed is computed once more after details_retry_wait seconds (None: no retry), and keeps
    the second result only when that one has them; it is marked "details_failed" if neither did."""
    compute = compute or market_api.compute_rows
    if details_retry_wait == "default":
        details_retry_wait = DETAILS_RETRY_WAIT_S   # read at call time, so the checks can set it to 0
    symbols = price_symbols(db, list(dict.fromkeys(tickers)), search)
    rows = compute(list(dict.fromkeys(symbols.values())), settings=settings, **compute_kw)
    # An NSE listing with too little history for the indicators (a recent move from BSE's SME board:
    # a few weeks of NSE bars) gives no row; the same symbol on BSE usually has the years they need.
    retry = {t: s[:-3] + ".BO" for t, s in symbols.items() if s not in rows and s.endswith(".NS")}
    if retry:
        rows.update(compute(list(dict.fromkeys(retry.values())), settings=settings, **compute_kw))
        symbols.update({t: s for t, s in retry.items() if s in rows})
    failed = list(dict.fromkeys(s for s in symbols.values() if s in rows and details_failed(rows[s])))
    if failed and details_retry_wait is not None:
        time.sleep(details_retry_wait)
        try:
            again = compute(failed, settings=settings, **compute_kw)
        except Exception:
            again = {}
        rows.update({s: r for s, r in again.items() if s in rows and not details_failed(r)})
    return {t: dict(rows[s], priced_as=s, details_failed=details_failed(rows[s]))
            for t, s in symbols.items() if s in rows}


def keep_previous(record, old, details_missing, eps_loaded=False, keep_stage=True):
    """Fill what Yahoo didn't return this time from the stored row `old`, in place; the fields kept.
    Only when the company-details request failed (details_missing) are its name and fields taken
    from before -- otherwise a blank there is Yahoo's answer (no P/E for a loss-making year) and is
    left blank. A blank statement field is taken from before: each statement is fetched on its own,
    and these figures change once a quarter or a year -- except EPS_FIELDS when the quarterly statement
    came back (eps_loaded) and the details did too: then a blank is the answer (see EPS_FIELDS). The
    Stage Analysis fields are taken from before when blank (a live recompute or the library job has no upload) --
    except with keep_stage=False, which the screener's publish passes for a ticker stage_analysis.json covers: there
    a blank IS the upload's answer (no Stage, no drift, not in a Stage 2 run), and filling it from the stored row
    kept the previous upload's values in the research library. The TheWrap export of 2026-12-19 leaves many fields
    blank on purpose, so after its first upload Claude chat read an old S4 next to a Pending Expert Take, an "S2 Weeks"
    for 97 stocks outside Stage 2 (the old weeks-in-any-stage figure) and the old PEAD word "No" (2026-12-20)."""
    if not old:
        return []
    new, prev = record["metrics"], old.get("metrics") or {}
    statement = tuple(f for f in STATEMENT_FIELDS if not (eps_loaded and not details_missing and f in EPS_FIELDS))
    # Never THESIS_FIELDS here: the screener publish takes the thesis from ticker_notes.json, so a blank one is a
    # thesis the owner cleared, and refilling it from the stored row would bring it back. The live lookup keeps
    # the stored thesis itself (lookup), as a recompute there has no notes file.
    fields = (INFO_FIELDS if details_missing else ()) + statement + (STAGE_FIELDS if keep_stage else ())
    kept = [f for f in fields if new.get(f) in (None, "") and prev.get(f) not in (None, "")]
    for f in kept:
        new[f] = prev[f]
    # The share count changes rarely, the price daily: a market cap is worked out again at today's close
    # from the kept count rather than kept from the stored row's older close.
    if "shares_outstanding" in kept and new.get("market_cap") in (None, "") and new.get("last_close"):
        new["market_cap"] = round(new["shares_outstanding"] * new["last_close"])
        kept.append("market_cap")
    old_name = str(old.get("company_name") or "")
    if details_missing and old_name and old_name != old.get("ticker"):
        record["company_name"] = old_name
        kept.append("company_name")
    return kept


def priced_record(ticker, row, source, settings=None, **record_kw):
    """market_api.public_record for a compute_priced row, keyed by the asked ticker."""
    record = market_api.public_record(row, source, settings=settings, **record_kw)
    record["ticker"] = ticker
    return record


def _held(db, tickers):
    """The tickers among `tickers` the screener's watchlists hold; none when the database cannot say (a check's
    fake without the query, a failed read) -- the lookup then resolves as it did before."""
    try:
        return set(db.held_tickers(list(tickers)))
    except Exception:
        return set()


def _prefer_held(db, ticker):
    """The NSE / BSE listing of the same symbol that a watchlist holds, when the resolved one is not held.

    A bare symbol or a name used to land on the NSE listing even when the owner holds the stock on BSE: the
    connector then computed the NSE listing live, with no Stage Analysis and Expert Take Pending, while the
    watchlist's BSE row had both (found 2026-12-20). Only the sibling under the same symbol is tried (SYMBOL.NS
    <-> SYMBOL.BO): the library's BSE listings are scrip codes, which no watchlist holds. A ticker typed with its
    suffix never comes here: that is the listing asked for."""
    if db is None or not ticker:
        return ticker
    base, _dot, suffix = ticker.rpartition(".")
    if not base or suffix not in ("NS", "BO"):
        return ticker
    siblings = [base + ".NS", base + ".BO"]
    held = _held(db, siblings)
    if not held or ticker in held:
        return ticker
    return next(t for t in siblings if t in held)


def resolve(db, query, yahoo=yahoo_symbol):
    """(ticker or None, how): how one query was matched -- "ticker", "decision", "listing", "similar",
    "yahoo" -- so a caller can say how sure the match is. A listing a watchlist holds wins over another
    listing of the same stock (`_prefer_held`, 2026-12-20)."""
    ticker, how = _resolve(db, query, yahoo)
    if how in ("decision", "listing", "similar", "yahoo"):
        ticker = _prefer_held(db, ticker)
    return ticker, how


def _resolve(db, query, yahoo=yahoo_symbol):
    text = " ".join(str(query or "").split())
    if not text:
        return None, ""
    up = text.upper()
    if TICKER_RE.match(up) and "." in up:
        return up, "ticker"        # a suffix says exactly which listing: ACME.NS (NSE), ACME.BO (BSE)
    if re.fullmatch(r"\d{6}", up):
        return up + ".BO", "ticker"   # a bare six-digit number is a BSE scrip code
    if db is not None:
        if TICKER_RE.match(up) and "." not in up:
            # A bare symbol is read as NSE first, like the library's own resolution (a company with
            # an NSE listing and a US ADR under one symbol gets the NSE one).
            # A listing a watchlist holds comes first (2026-12-20): the owner's BSE holding over the NSE listing.
            order = [up + ".NS", up + ".BO", up]
            held = _held(db, order)
            for t in order:
                if t in held:
                    return t, "ticker"
            known = db.known_tickers(order)
            for t in order:
                if t in known:
                    return t, "ticker"
        key = match_key(text)
        if key:
            hit = db.alias_ticker(key)
            if hit:
                return hit, "decision"
            exact = db.listings_exact(key)
            if exact:
                return _best_listing(exact), "listing"
            starting = db.listings_starting(key) if len(key) >= 5 else []
            if len(key) >= 5 and len({r["match_key"] for r in starting}) == 1:
                return _best_listing(starting), "listing"
            try:
                similar = db.listings_similar(key)
            except Exception:
                similar = []
            # Taken only when close and clearly ahead of the next company: "Zeta Industries" scores 0.61
            # against "Zed Industries", too loose to call, so Yahoo decides.
            best = similar[0]["match_key"] if similar else None
            rivals = [r["score"] for r in similar if r["match_key"] != best]
            if best and similar[0]["score"] >= SIMILAR_MIN and similar[0]["score"] - max(rivals, default=0) >= SIMILAR_LEAD:
                return _best_listing([r for r in similar if r["match_key"] == best]), "similar"
    found = yahoo(text)
    if found:
        return found, "yahoo"
    if TICKER_RE.match(up) and db is None:
        return up, "ticker"
    return None, ""


def last_completed_session(ticker, now=None):
    """The date of the ticker's exchange's last settled session: today in the exchange's own
    timezone once its close plus stock_data.SESSION_SETTLE_MINUTES has passed, else the weekday
    before; weekends skipped, holidays not known (they only cost an hourly recheck)."""
    now = now or datetime.now(timezone.utc)
    tz, close_h, close_m = stock_data.EXCHANGE_SESSIONS[stock_data.exchange_session(ticker)]
    local = now.astimezone(ZoneInfo(tz))
    settled = local.replace(hour=close_h, minute=close_m, second=0, microsecond=0) \
        + timedelta(minutes=stock_data.SESSION_SETTLE_MINUTES)
    day = local.date() if local >= settled else local.date() - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def is_stale(row, now=None):
    """True when a stored row should be computed again: older than STALE_HOURS, or a session behind
    its exchange (its prices end before last_completed_session) and older than BEHIND_RECHECK_MINUTES."""
    now = now or datetime.now(timezone.utc)
    try:
        computed = datetime.fromisoformat(str(row.get("as_of")).replace("Z", "+00:00"))
        if computed.tzinfo is None:
            computed = computed.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return True
    age = (now - computed).total_seconds()
    if age > STALE_HOURS * 3600:
        return True
    try:
        behind = datetime.strptime(str(row.get("data_end"))[:10], "%Y-%m-%d").date() < \
            last_completed_session(str(row.get("ticker") or ""), now)
    except ValueError:
        behind = False
    return behind and age > BEHIND_RECHECK_MINUTES * 60


def screener_settings(db):
    """The screener's saved calc settings over the defaults (the defaults alone without a database)."""
    settings = dict(stock_data.DEFAULT_SETTINGS)
    if db is not None:
        try:
            saved = db.calc_settings()
        except Exception:
            saved = {}
        settings.update({k: v for k, v in saved.items() if k in settings})
    return settings


def lookup(queries, refresh=False, db=None, compute=None, yahoo=yahoo_symbol, search=yahoo_search):
    """[{query, found, ticker, how, record, live, note}] for up to MAX_QUERIES names or tickers, in the
    order asked; record is market_api.public_record's shape. Never raises for a bad name or a Yahoo
    miss: those come back found=False with a note."""
    queries = [q for q in queries if str(q or "").strip()][:MAX_QUERIES]
    settings = screener_settings(db)
    resolved = [(q, *resolve(db, q, yahoo)) for q in queries]
    tickers = list(dict.fromkeys(t for _, t, _ in resolved if t))
    stored = db.rows(tickers) if db is not None and tickers else {}
    need = [t for t in tickers if refresh or t not in stored or is_stale(stored[t])]
    fresh, priced_as = {}, {}
    if need:
        rows = compute_priced(need, settings, db=db, compute=compute, search=search)
        for t, row in rows.items():
            priced_as[t] = row["priced_as"]
            old = stored.get(t) or {}
            sentiment = ((old.get("ai") or {}).get("sentiment") or {}).get("sentiment")
            prev = old.get("metrics") or {}
            stage = {f: prev[f] for f in STAGE_FIELDS + THESIS_FIELDS
                     if row.get(f) in (None, "") and prev.get(f) not in (None, "")}
            if sentiment or stage:
                # A screener ticker's guarded Sentiment and its Stage Analysis (only the screener's
                # publish has those, from the weekly upload), so Expert Take and its reasons match the
                # dashboard's: the verdict is Stage-led since 2026-10-31, and without the stored Stage a
                # live recompute read Pending.
                row.update(stage)
                # Target Upside % is the stored mean target over THIS row's close, not the stored figure, which was
                # worked out at the close of the day it was published (stage_analysis.live_target_upside).
                if row.get("target_avg") is not None:
                    row["target_upside"] = live_target_upside(row)
                if sentiment:
                    row["sentiment"] = sentiment
                # Conviction (2026-11-29) from that Sentiment and the stored Strength Scans count (carried with the
                # Stage fields): the scan groups are not in the database, and without this a live recompute -- every
                # lookup on a weekend, when no publish runs -- stored the row with no Conviction until the next publish.
                # Before the verdict, whose reasons name it.
                row["conviction"] = conviction_for_row(row, None, strength_count=row.get("strength_scans"))["label"]
                from expert_views import attach_expert_take   # here, as market_api does: a stored row needs none of it
                attach_expert_take(row, {})
            record = priced_record(t, row, "live", settings=settings)
            keep_previous(record, old, row.get("details_failed"), row.get("eps_history_loaded"))
            if not record["ai"] and old.get("ai"):
                record["ai"] = dict(old["ai"])
                # The stored write-up's verdict_note was worked out against the verdict of its publish; this
                # row's Expert Take was just recomputed (2026-12-18, market_api.expert_write_up).
                if record["ai"].get("expert"):
                    record["ai"]["expert"] = market_api.expert_write_up(record["ai"]["expert"],
                                                                         record["metrics"].get("expert_take"))
            fresh[t] = record
        if db is not None and fresh:
            db.save(list(fresh.values()))
    out = []
    for q, ticker, how in resolved:
        record = fresh.get(ticker) or stored.get(ticker)
        if record:
            out.append({"query": q, "found": True, "ticker": ticker, "how": how, "record": record,
                        "live": ticker in fresh, "priced_as": priced_as.get(ticker, ticker), "note": ""})
        else:
            note = (f"{ticker}: Yahoo returned no price data"
                    + (" (no Yahoo symbol found for this BSE scrip code; try SYMBOL.BO)" if BSE_CODE_RE.match(ticker) else "")
                    if ticker else "no listed company matches this name; try the ticker (e.g. ABC.NS for NSE, ABC.BO for BSE)")
            out.append({"query": q, "found": False, "ticker": ticker, "how": how, "record": None, "live": False, "note": note})
    return out


def labelled(result, groups=None, settings=None, catalog=None):
    """One lookup result as a model reads it best: metrics by group under their screener labels, the
    screener's definition of each metric shown, the explain text and the AI write-ups -- the same shape
    as kg_api.market_metrics in the research library's database."""
    if not result["found"]:
        return {"query": result["query"], "found": False, "ticker": result["ticker"], "note": result["note"]}
    record = result["record"]
    catalog = catalog or market_api.catalog(settings)
    picked = market_api.select_groups(record, groups)
    by_field = {c["field"]: c for c in catalog}
    metrics, definitions = {}, {}
    for group, values in picked.items():
        if group == market_api.AI_GROUP:
            continue
        metrics[group] = {}
        for field, value in values.items():
            c = by_field.get(field, {"label": field, "description": ""})
            metrics[group][c["label"]] = value
            if group != "explain" and c.get("description"):
                definitions[c["label"]] = c["description"]
    out = {"query": result["query"], "found": True, "ticker": result["ticker"], "company": record.get("company_name"),
           "exchange": record.get("exchange"), "currency": record.get("currency"), "price_date": record.get("data_end"),
           "computed_at": record.get("as_of"), "computed_now": result["live"], "metrics": metrics, "definitions": definitions,
           "note": f"Computed by the user's stock screener from Yahoo Finance daily bars (not a live quote); prices in "
                   f"{record.get('currency') or '?'}. Cite figures as (screener, <price_date>)."}
    if market_api.AI_GROUP in picked:
        out["ai_views"] = picked[market_api.AI_GROUP]
    if result.get("priced_as") and result["priced_as"] != result["ticker"]:
        out["priced_as"] = result["priced_as"]
        out["note"] += f" Prices are Yahoo's {result['priced_as']} ({record.get('exchange')})."
    if result["how"] in ("similar", "yahoo"):
        out["matched_by"] = ("closest listed name" if result["how"] == "similar" else "Yahoo symbol search") \
            + f" -- check that {record.get('company_name')} is the company meant"
    return out
