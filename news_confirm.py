"""A second question before a news item or a broker change counts in Sentiment (owner, 2026-12-27).

The searches behind Expert Take and Sentiment ask for the news of a window ("the last 14 days ... with the exact date of
each"), and the small search model fits an older story to it: an order won in August came back dated last week, and one
plan approved in summer was stored under three dates in six weeks. The same searches called a raised price target an
upgrade, and a website author a broker. Each is worth a point (fundamentals_eval.sentiment_for_row), and on 2026-12-27
eight of 163 Sentiment labels were wrong because of one.

Asked plainly when a story was FIRST announced, the same model finds the right date. So every item that would count is
asked about once, on its own, before it does:
- a news event of Expert Take's news step (`news_upside` / `news_risk`): when was it first reported, and was it what it is
  called? Its first date replaces the one it was given, so an old story ends by the ordinary 14-day rule.
- a broker change of the Sentiment view (`analyst_action`): did that firm change its own rating, when, and is it a broker?
  The newest real change among the firms the coverage names counts.

The question never shows the date the item was given, nor the window: they are what the date was fitted to. The outcome is
kept on the item (`check` / `analyst_check`): "confirmed" counts; "wrong" and "unclear" do not. No answer (the search
failed, or replied from memory without searching) leaves it open: not counted, and both jobs ask again at the end of
every run (`sweep`). Asked as an item is written (expert_views.generate_expert_view,
fundamentals_eval.generate_fundamental_view), so the dashboard's Re-analyze does it too.

It uses the search chains of the steps it belongs to (Settings · Models: E1 for news, F2 for brokers). Logs are public:
tickers (masked there) and outcomes only, never a story."""

import concurrent.futures
import copy
import re
from datetime import date, datetime, timezone

import llm_util
import model_settings

CONFIRMED, WRONG, UNCLEAR = "confirmed", "wrong", "unclear"
SWEEP_PASSES = 3

_MONTH = (r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?"
          r"|Nov(?:ember)?|Dec(?:ember)?)\.?")
_DAY = r"\d{1,2}(?:st|nd|rd|th)?"
_DATE = (rf"(?:\b(?:on|in|dated)\s+)?(?:\b20\d\d-\d\d-\d\d|\b\d{{1,2}}[/.]\d{{1,2}}[/.]20\d\d|\b{_MONTH}\s+{_DAY}(?:,?\s+20\d\d)?"
         rf"|\b{_DAY}\s+{_MONTH}(?:,?\s+20\d\d)?|\b{_MONTH},?\s+20\d\d)(?!\w)")


def without_dates(text):
    """A claim without the days and months it was given; amounts, products and plan years ("through 2027") stay."""
    t = re.sub(rf"\(\s*{_DATE}\s*\)", "", str(text or ""))
    t = re.sub(_DATE, "", t)
    t = re.sub(r"[\s,;:]+\)", ")", t)
    t = re.sub(r"\s+([.,;:)])", r"\1", re.sub(r"\s+", " ", t))
    return t.strip(" -–*:;,")


def _company(row):
    from stock_data import get_exchange_label
    ticker = str(row.get("ticker") or "")
    bare = ticker.rsplit(".", 1)[0] if ticker.endswith((".NS", ".BO")) else ticker
    name = row.get("company_name")
    return (f"{name} ({bare})" if name and name != ticker else bare), get_exchange_label(row.get("market"), ticker)


def _day(text):
    """The YYYY-MM-DD in `text` as a date; None for UNKNOWN; ValueError for a day that does not exist."""
    m = re.search(r"\b(20\d\d-\d\d-\d\d)\b", str(text or ""))
    return date.fromisoformat(m[1]) if m else None


# --- news events -------------------------------------------------------------------------------------------------------

def news_question(row, event):
    name, listing = _company(row)
    return f"""You are checking one news claim about the {listing} company {name}.

CLAIM: {without_dates(event.get("quote"))}

Search the web for the FIRST public report of exactly this event: the company's own announcement, the exchange filing, or the earliest news article. Websites often repeat an older story later, so never give the date of a later article, a stock page or a summary. If the claim says something was completed, approved or started, give the date of that step, not of an earlier plan.

Answer with exactly these three lines and nothing else:
DATE: the day it was first announced, as YYYY-MM-DD with the year the source prints, or UNKNOWN
FAIR: YES if what happened is fairly described as "{event.get("category")}" for {name} itself, NO if it is not, UNKNOWN if you cannot tell
SOURCE: the website that gives this date"""


def read_news_answer(text):
    """(first day or None, fair True / False / None, source). ValueError when the lines are missing: a failed try."""
    t = str(text or "")
    day = re.search(r"DATE:\W*(20\d\d-\d\d-\d\d|UNKNOWN)", t, re.I)
    fair = re.search(r"FAIR:\W*(YES|NO|UNKNOWN)\b", t, re.I)
    if not day or not fair:
        raise ValueError("not in the form asked for")
    source = re.search(r"SOURCE:[ \t*`]*([^\n]*)", t, re.I)
    return _day(day[1]), {"YES": True, "NO": False}.get(fair[1].upper()), (source[1].strip(" *`")[:80] if source else "")


def settle_event(event, answer, today):
    """`event` with the answer applied. Its date becomes the first report's, never a later one: a later date is
    somebody repeating the story, and must not lengthen its life."""
    first, fair, source = answer
    if fair is False:
        return {**event, "check": WRONG}
    if fair is None or first is None or first > today:
        return {**event, "check": UNCLEAR}
    given = str(event.get("date"))[:10]
    out = {**event, "check": CONFIRMED, "date": min(first.isoformat(), given), "check_source": source}
    return out if out["date"] == given else {**out, "said_date": given}


def open_events(view, today=None):
    """The keys of the view's news events that Sentiment would count and nobody has answered for yet."""
    from fundamentals_eval import countable_news
    return [k for k in countable_news(view, today) if not view[k].get("check")]


def check_events(client, view, row, today=None):
    """Ask about each open news event of an Expert Take view, in place. False when one got no answer."""
    today = today or datetime.now(timezone.utc).date()
    answered = True
    for key in open_events(view, today):
        answer = _ask(client, "E1", news_question(row, view[key]), row.get("ticker"), read_news_answer)
        if answer is None:
            answered = False
            continue
        view[key] = settle_event(view[key], answer, today)
        print(f"  [news check] {row.get('ticker')}: {view[key]['check']}"
              + (", first reported earlier" if view[key].get("said_date") else ""))
    return answered


# --- broker changes ----------------------------------------------------------------------------------------------------

def broker_question(row, view):
    name, listing = _company(row)
    return f"""You are checking what was reported about analyst ratings of the {listing} company {name}.

REPORTED: {without_dates(view.get("analyst_coverage"))} | {view.get("analyst_action")} by {view.get("analyst_firm")}

For each firm that is said to have upgraded or downgraded the stock, search the web for what that firm really did. A higher or lower price target, a repeated rating, new coverage, or a change to another measure (such as an economic moat or a credit rating) is NOT an upgrade or a downgrade of the stock.

Answer with one line per firm and nothing else, in this form:
FIRM | CHANGE | OLD RATING | NEW RATING | DATE | KIND

CHANGE is UPGRADE or DOWNGRADE only if that firm changed its own rating of the stock (for example from Hold to Buy), otherwise NONE.
DATE is the day of that rating change as YYYY-MM-DD.
KIND is the word BROKER only for a brokerage, an investment bank or a research house whose ratings the financial press reports (such as Morgan Stanley, Kotak or Jefferies). It is the word WEBSITE for a website, an algorithm, or an author on a site such as Seeking Alpha, even when that author goes by a name like a firm's ("... Research", "... Advisors", "... Capital").
Write UNKNOWN for anything you cannot confirm."""


def read_broker_answer(text):
    """[{firm, change, old, new, day, kind}]. ValueError when there is no such line, or one with another KIND."""
    out = []
    for line in str(text or "").splitlines():
        cells = [c.strip(" *`") for c in line.strip().strip("|").split("|")]
        if len(cells) < 6 or cells[1].upper() not in ("UPGRADE", "DOWNGRADE", "NONE", "UNKNOWN"):
            continue
        if cells[5].upper() not in ("BROKER", "WEBSITE", "UNKNOWN"):
            raise ValueError("not in the form asked for")
        out.append({"firm": cells[0], "change": cells[1].upper(), "old": cells[2], "new": cells[3], "day": _day(cells[4]),
                    "kind": cells[5].upper()})
    if not out:
        raise ValueError("not in the form asked for")
    return out


def settle_analyst(view, rows, today):
    """Put the newest real rating change into the view, or take the broker change out of it when there is none: a change
    by a broker, from one rating to another, dated inside the window the view's search covered (back to the last results)."""
    from fundamentals_eval import NON_ANALYST_SOURCES, search_window_days
    window = view.get("search_window_days") or search_window_days()
    real = [r for r in rows if r["change"] in ("UPGRADE", "DOWNGRADE") and r["kind"] == "BROKER"
            and r["old"].lower() != r["new"].lower() and r["day"] and 0 <= (today - r["day"]).days <= window
            and not any(src in r["firm"].lower() for src in NON_ANALYST_SOURCES)]
    last = max(real, key=lambda r: r["day"]) if real else None
    view["analyst_said"] = f"{view.get('analyst_action')} by {view.get('analyst_firm')}"
    view.update(analyst_action=last["change"].lower() if last else None, analyst_firm=last["firm"] if last else None,
                analyst_date=last["day"].isoformat() if last else None, analyst_check=CONFIRMED if last else WRONG)


def open_analyst(view):
    """True for a Sentiment view whose broker change nobody has answered for yet."""
    from fundamentals_eval import analyst_change
    return bool(analyst_change(view)[0]) and not view.get("analyst_check")


def check_analyst(client, view, row, today=None):
    """Ask about a Sentiment view's open broker change, in place, and score the view again. False without an answer."""
    from fundamentals_eval import rescore
    if not open_analyst(view):
        return True
    rows = _ask(client, "F2", broker_question(row, view), row.get("ticker"), read_broker_answer)
    if rows is None:
        return False
    settle_analyst(view, rows, today or datetime.now(timezone.utc).date())
    rescore(view)
    print(f"  [broker check] {row.get('ticker')}: {view['analyst_check']}")
    return True


# --- asking ------------------------------------------------------------------------------------------------------------

def _ask(client, step, prompt, subject, read):
    """One grounded question down `step`'s search chain: what read(reply) returns, or None when no try gave an answer. A
    reply with no search in its record is the model's memory, which cannot know last month's news: a failed try."""
    from stock_data import load_settings
    settings = load_settings()
    budget = model_settings.search_budget(step, settings)
    usable = llm_util.SearchReplyCheck(rechecks=0)

    def answer(resp):
        usable(resp)
        if not llm_util.search_query_count(resp):
            raise ValueError("answered without searching")
        return read(llm_util.reply_text(resp))

    return llm_util.run_model_ladder(client, prompt, model_settings.tiers(step, settings),
                                     lambda m: model_settings.search_config(m, budget), label="second-question",
                                     subject=subject, timeout=llm_util.SEARCH_TIMEOUT_SECONDS, on_success=answer)[0]


def sweep(client, store, scope, snapshot, is_open, check, save, lock, fuse, workers):
    """The closing pass of both jobs: ask again about every stock of `scope` whose stored view still has an open item --
    the search failed for it, it was carried over unanswered, or it was stored before 2026-12-27. Up to SWEEP_PASSES
    times, each over what is still open: on 2026-12-27 Google's search model was too busy for 97% of the calls, and one
    pass got 5 of 18 answers. In place: the view stays the same object with the same as_of, so the run's kept / new
    counts do not move. Counted on the run's own FailureFuse: a search that is down stops the pass and fails the run, and
    the slot's retry asks again. Returns how many are still open."""
    rows = {r["ticker"]: r for results in snapshot["per_market"].values() for r in results}
    still_open = lambda: [tk for tk in store if tk in scope and is_open(store[tk])]

    def one(tk):
        if fuse.tripped:
            return
        with lock:
            view = copy.deepcopy(store[tk])
        fuse.record(not check(client, view, rows.get(tk) or {"ticker": tk}))
        with lock:
            store[tk].update(view)
            save(store)

    for _ in range(SWEEP_PASSES):
        todo = still_open()
        if not todo or fuse.tripped:
            break
        print(f"Asking the second question for {len(todo)} stock(s) with an unconfirmed news item")
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(one, todo))
    return len(still_open())
