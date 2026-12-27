"""Conviction (owner, 2026-11-29): High / Medium / Low beside Expert Take -- how strongly the business and the
market's own screens back the stock. It never changes the Expert Take verdict (Stage + TA Rules), which stays the
"when"; Conviction is the "how much": "Accumulate · High" is a strong Stage 2 stock the business backs too, and a stock
Expert Take holds because it is more than 10% above its 10W EMA, with Positive Sentiment and six strength scans, reads
"Hold · High" -- a leader to add once it cools.

Points (owner's choices, 2026-11-29):
  Sentiment         Positive +1, Negative -1 (Sentiment already carries Curr Result + Curr Mgmt, analyst actions,
                    material news and the ownership buying / selling scans)
  Strength scans    for a stock the Stage export scanned (Scan Count present): 3-5 of its scans in the owner's
                    "strength" group +1, 6 or more +2. The "bearish" and "flow_buy" groups are counted in Sentiment
                    (fundamentals_eval.sentiment_for_row), which feeds this grade, so they are not counted again.
  Price proxy       for a stock with no scans (the US, or no strength group set yet): weekly Mansfield RS above 0
                    and within 10% of the 52-week high +1; RS above 10 and within 5% of it +2. That is roughly what
                    the strength scans select (on 2026-11-29 India stocks with 6+ scans had a median weekly RS of +14
                    and sat 8.5% under their 52-week high; those with none, -3 and 25%).
  Weak price        weekly RS below -10 and more than 25% under the 52-week high -1, for every stock (owner,
                    2026-12-26). Until then weak price could never subtract: a stock 45% under its high, on Caution,
                    read High on its scans alone. With Positive Sentiment it comes to 0, Medium, on purpose (owner's
                    choice): the business is fine and Expert Take handles the timing.
  Grade             +2 or more High, -1 or less Low, else Medium.

The scan GROUPS are the owner's, kept in settings.json (`scan_groups`: strength / flow_buy / bearish / growth, each a
list of scan names) and edited in Settings. flow_buy (+1), bearish (-1) and growth (+1, only when Curr Result has no
word) count in Sentiment (fundamentals_eval._scan_signals). No scan name is written here: this repo is public, and the names come from the
uploaded export. Until a strength group is set, every stock uses the price proxy.
The two ownership groups (flow_buy, bearish) and the two credit-rating ones (rating_up, rating_down; owner, 2026-12-27) read the export's Wrap scans and further screens as well as the StockScans
list (owner, 2026-12-26), whichever column a scan sits in: one moved between them on 2026-12-24. Strength and growth read
the StockScans list only -- the 3 and 6 were set for that list, and the Wrap scans hold warnings too.

Stdlib only, and its own module: an edit in stock_data.py marks the stored snapshot stale (its code fingerprint).
"""

SCAN_GROUP_KEYS = ("strength", "flow_buy", "bearish", "growth", "rating_up", "rating_down")
# The owner's use (2026-11-29): Sentiment counts only scans about who owns or trades the shares -- institutional
# or FII/DII buying and insider buying (+1), insider selling (-1); price-and-volume screens go to Strength.
SCAN_GROUP_LABELS = {"strength": "Strength / breakout (Conviction)",
                     "flow_buy": "Ownership buying: institutions, insiders (Sentiment +1)",
                     "bearish": "Ownership selling: insiders (Sentiment -1)",
                     "growth": "Growth: fills a missing Curr Result (Sentiment +1)",
                     "rating_up": "Credit rating upgraded (Sentiment +1)",
                     "rating_down": "Credit rating downgraded (Sentiment -1)"}
# The Scans cell's hover lists the names under these headings, in this order (plus "Not counted").
SCAN_GROUP_SHORT = {"strength": "Strength", "flow_buy": "Ownership buying", "bearish": "Ownership selling",
                    "growth": "Growth", "rating_up": "Credit rating up", "rating_down": "Credit rating down"}
CONVICTION_VALUES = ["High", "Medium", "Low"]          # best-first, as every categorical is declared
STRENGTH_ONE, STRENGTH_TWO = 3, 6                       # strength scans for +1 / +2
PROXY_ONE = (0.0, 10.0)                                 # (weekly RS above, within % of the 52-week high) for +1
PROXY_TWO = (10.0, 5.0)                                 # ... for +2
WEAK_PRICE = (-10.0, 25.0)                              # weekly RS below, and more than % under the high, for -1
WRAP_GROUPS = ("flow_buy", "bearish", "rating_up", "rating_down")   # these read the Wrap lists too
HIGH_AT, LOW_AT = 2, -1


def normalize_groups(groups):
    """{key: [name, ...]} for the six groups, from whatever settings.json holds (missing, None, junk -> empty).
    Names are compared case-insensitively and trimmed; a name listed in two groups counts in the first only
    (SCAN_GROUP_KEYS order), so one scan never counts twice."""
    out, seen = {k: [] for k in SCAN_GROUP_KEYS}, set()
    groups = groups if isinstance(groups, dict) else {}
    for key in SCAN_GROUP_KEYS:
        names = groups.get(key)
        for name in names if isinstance(names, list) else []:
            n = str(name).strip()
            if n and n.lower() not in seen:
                seen.add(n.lower())
                out[key].append(n)
    return out


def _names(row, *fields):
    """The scan names in the row's `fields`, in order, each once (case ignored)."""
    out = {}
    for field in fields:
        for name in (row or {}).get(field) or []:
            if isinstance(name, str) and name.strip():
                out.setdefault(name.strip().lower(), name)
    return list(out.values())


def scans_in_group(row, groups, key):
    """The row's scans that are in group `key`, in the order the export wrote them. An ownership or credit-rating group
    looks in the Wrap scans and the further screens too (WRAP_GROUPS)."""
    wanted = {n.lower() for n in normalize_groups(groups)[key]}
    fields = ("scans", "wrap_scans", "wrap_extra_scans") if key in WRAP_GROUPS else ("scans",)
    return [s for s in _names(row, *fields) if s.strip().lower() in wanted]


def group_options(tickers, groups, wrap_names=()):
    """{group key: the scan names Settings offers for it}: every name in the stored upload's lists that the group reads
    (`tickers` = stage_analysis.json's entries, `wrap_names` its full list of Wrap scans, so one no stock matched this
    week can be picked), plus the names already saved, which the latest upload may not carry."""
    groups = normalize_groups(groups)
    entries = [e for e in (tickers or {}).values() if isinstance(e, dict)]

    def merged(fields, keys, extra=()):
        # The last list decides a name's spelling, so the saved names come last: Streamlit raises on a default that is
        # not an option, and with `wrap_names` last a change of capitals in the export would have kept Settings shut.
        lists = [{"n": _names(e, *fields)} for e in entries] + [{"n": list(extra)}] + [{"n": groups[k]} for k in keys]
        return sorted({n.strip().lower(): n for x in lists for n in _names(x, "n")}.values(), key=str.lower)

    plain = merged(("scans",), [k for k in SCAN_GROUP_KEYS if k not in WRAP_GROUPS])
    wide = merged(("scans", "wrap_scans", "wrap_extra_scans"), SCAN_GROUP_KEYS, wrap_names)
    return {k: (wide if k in WRAP_GROUPS else plain) for k in SCAN_GROUP_KEYS}


def strength_scan_count(row, groups):
    """How many of the row's scans are strength scans -- the Strength Scans column and what Conviction counts --
    or None when the stock was not scanned or no strength scan is chosen yet (so a blank never reads as 0)."""
    groups = normalize_groups(groups)
    if (row or {}).get("scan_count") is None or not groups["strength"]:
        return None
    return len(scans_in_group(row, groups, "strength"))


def grouped_scans(row, groups):
    """[(heading, [names])] for the Scans cell's hover: each group in SCAN_GROUP_KEYS order, then "Not counted";
    empty headings left out."""
    groups = normalize_groups(groups)
    names = [s for s in ((row or {}).get("scans") or []) if isinstance(s, str)]
    out, used = [], set()
    for key in SCAN_GROUP_KEYS:
        mine = scans_in_group({"scans": names}, groups, key)      # this cell's own list, never the Wrap ones
        used.update(s.lower() for s in mine)
        if mine:
            out.append((SCAN_GROUP_SHORT[key], mine))
    rest = [s for s in names if s.lower() not in used]
    if rest:
        out.append(("Not counted", rest))
    return out


def _num(x):
    return x if isinstance(x, (int, float)) and not isinstance(x, bool) and x == x else None


def conviction_for_row(row, groups=None, strength_count=None):
    """{"label": High / Medium / Low, "points", "reasons": [...], "basis": "scans" | "price", "strength_scans"}
    for one row. Call it after the row's Sentiment is attached (stock_data.apply_view_fields_to_rows).

    `strength_count`: the row's stored Strength Scans count, for a caller that has it but not the scan groups --
    market_lookup's live recompute of a screener ticker (the groups live in the data repo's settings.json; the
    research library has only each row's count). None means "work it out from `groups`", the dashboard's way; a
    count given for a scanned stock stands in for the groups, so the grade is the one the publish stored."""
    row = row or {}
    groups = normalize_groups(groups)
    points, reasons = 0, []
    sentiment = row.get("sentiment")
    if sentiment == "Positive":
        points += 1
        reasons.append("Sentiment Positive (+1)")
    elif sentiment == "Negative":
        points -= 1
        reasons.append("Sentiment Negative (-1)")
    rs, dist = _num(row.get("rs_weekly")), _num(row.get("week52_distance"))
    weak = rs is not None and dist is not None and rs < WEAK_PRICE[0] and dist > WEAK_PRICE[1]
    scanned = row.get("scan_count") is not None
    given = _num(strength_count)
    if scanned and (given is not None or groups["strength"]):
        basis = "scans"
        strong = [] if given is not None else scans_in_group(row, groups, "strength")
        n = int(given) if given is not None else len(strong)
        p = 2 if n >= STRENGTH_TWO else (1 if n >= STRENGTH_ONE else 0)
        points += p
        reasons.append(f"{n} strength scan(s) ({p:+d})" + (f": {', '.join(strong)}" if strong else ""))
        count = n
    else:
        basis, count = "price", strength_scan_count(row, groups)
        if rs is None or dist is None:
            reasons.append("Weekly RS or 52-week high unknown (+0)")
        elif not weak:                                            # a weak price has its own line below
            p = 2 if rs > PROXY_TWO[0] and dist <= PROXY_TWO[1] else (
                1 if rs > PROXY_ONE[0] and dist <= PROXY_ONE[1] else 0)
            points += p
            reasons.append(f"Weekly RS {rs:+.1f}, {dist:.1f}% under the 52-week high ({p:+d})")
    if weak:
        points -= 1
        reasons.append(f"Weak price: weekly RS {rs:+.1f}, {dist:.1f}% under the 52-week high (-1)")
    label = "High" if points >= HIGH_AT else ("Low" if points <= LOW_AT else "Medium")
    return {"label": label, "points": points, "reasons": reasons, "basis": basis, "strength_scans": count}


def conviction_hover(row):
    """The Conviction cell's hover (owner, 2026-11-29): each part with its points, and under the Sentiment line WHY
    Sentiment is what it is (its own drivers from `sentiment_detail`), so the grade can be read without the Sentiment
    cell beside it. The export's warnings and the surveillance list are named last, uncounted (owner, 2026-12-26). A Neutral or Unknown Sentiment adds nothing but is still listed, with its parts."""
    row = row or {}
    detail = row.get("conviction_detail") or {}
    if not row.get("conviction"):
        return ""
    reasons = list(detail.get("reasons") or [])
    sentiment = row.get("sentiment") or "Unknown"
    if not any(r.startswith("Sentiment ") for r in reasons):
        reasons.insert(0, f"Sentiment {sentiment} (+0)")
    sdet = row.get("sentiment_detail") or {}
    drivers = [str(d) for d in (sdet.get("drivers") or []) if d]
    if sdet.get("basis") == "export":
        why = "; ".join(drivers) + f" = {sdet.get('points', 0):+d}" if drivers else ""
    else:
        why = ("AI rule: " + "; ".join(drivers)) if drivers else ""
    lines = [f"Conviction {row['conviction']} ({detail.get('points', 0):+d}):"]
    for r in reasons:
        lines.append("• " + r)
        if why and r.startswith("Sentiment "):
            lines.append("   ↳ " + why)
    noted = _names(row, "wrap_warnings") + ([str(row["wrap_asm"])] if row.get("wrap_asm") else [])
    if noted:
        lines.append("FYI, not counted: " + ", ".join(noted))
    return "\n".join(lines)
