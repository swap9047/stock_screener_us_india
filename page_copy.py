"""The copy of the owner's Scan matrix page that the screener app shows (owner, 2027-01-01).

The Scan matrix is a private page on claude.ai, refreshed from a phone. claude.ai is not reachable everywhere the
screener app is, so after each refresh the page sends a copy of itself and of its saved data, and the app draws it:

  page  --save_page_copy (api/mcp.py)-->  kg_market_meta["page_copy"]  --GET /api/market?page_copy=latest-->  app.py

The page sends its own source with the data, so the copy is always the same version as the original and nothing about the
page -- its scans, labels, lists -- is written in this public repo. Only the newest copy is kept, in one row: no new table.

A copy is code that came in over the network, so it is never trusted with the app's own page:
  * `check` refuses anything that is not a page plus the saved documents it reads;
  * `frame_html` runs it in a sandboxed frame WITHOUT allow-same-origin. Streamlit's own iframe shares the app's origin,
    where the stored sign-in token lives, so a page put straight into it could read that token;
  * its content policy lets it load fonts and nothing else, so it cannot send the data anywhere.

Stdlib only: the Vercel functions import it (`fetch` imports requests, which only the app calls).
"""

import base64
import binascii
import json
import re
import zlib
from datetime import datetime, timezone

META_KEY = "page_copy"
MAX_SENT = 1_050_000          # characters in one send; claude.ai passes on at most 1 MiB a call
MAX_OPENED = 20_000_000       # bytes either part may unpack to
_ID = re.compile(r"^[a-z0-9]{6,40}$")
_DOC = re.compile(r"^(latest|days|meta|settings)/[A-Za-z0-9._-]{1,60}$")


def _unpack(text, what):
    """The bytes of a base64 gzip string; ValueError names `what` when it is not one or unpacks to too much."""
    try:
        raw = base64.b64decode(text, validate=True)
        opener = zlib.decompressobj(31)
        out = opener.decompress(raw, MAX_OPENED + 1)
    except (binascii.Error, ValueError, zlib.error):
        raise ValueError(f"{what} is not base64 gzip") from None
    if len(out) > MAX_OPENED:
        raise ValueError(f"{what} is too large")
    if not opener.eof:
        raise ValueError(f"{what} is cut short")
    return out


def open_copy(record):
    """(page source, {document path: document}) of a stored or sent copy; ValueError says what is wrong with it."""
    try:
        page = _unpack(record["page"], "page").decode("utf-8")
        docs = json.loads(_unpack(record["data"], "data"))
    except UnicodeDecodeError:
        raise ValueError("the copy is not valid text") from None
    except json.JSONDecodeError:
        raise ValueError("data is not JSON") from None
    if not page.lstrip()[:15].lower().startswith("<!doctype html"):
        raise ValueError("page is not an HTML document")
    if not isinstance(docs, dict) or not all(_DOC.match(k) and isinstance(v, dict) for k, v in docs.items()):
        raise ValueError("data must hold the page's saved documents by path")
    if "meta/latest" not in docs:
        raise ValueError("data has no saved refresh")
    return page, docs


def check(args):
    """The record to store for what the page sent; ValueError otherwise."""
    page, data = args.get("page"), args.get("data")
    if not (isinstance(page, str) and isinstance(data, str) and page and data):
        raise ValueError("pass page and data: the page's source and its saved data, each gzipped and base64-encoded")
    if len(page) + len(data) > MAX_SENT:
        raise ValueError(f"the copy is too large: {(len(page) + len(data)) // 1000} KB, at most {MAX_SENT // 1000}")
    if not (isinstance(args.get("id"), str) and _ID.match(args["id"])):
        raise ValueError("pass id: the refresh's own id")
    try:
        saved = datetime.fromisoformat(str(args.get("saved_at")).replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("pass saved_at: when the page was refreshed, as an ISO time") from None
    if saved.tzinfo is None:
        raise ValueError("saved_at needs a time zone")
    record = {"id": args["id"], "saved_at": saved.astimezone(timezone.utc).isoformat(timespec="seconds"),
              "received_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "page": page, "data": data}
    open_copy(record)
    return record


def save(db, args):
    """(reply, is_error) for one save_page_copy call. The stored copy is replaced whole, and only by one that opens."""
    try:
        record = check(args)
    except ValueError as e:
        return {"error": str(e)}, True
    db.save_meta(META_KEY, json.dumps(record))
    return {"saved": True, "id": record["id"], "saved_at": record["saved_at"],
            "kb": (len(record["page"]) + len(record["data"])) // 1000}, False


def response(db):
    """(body, status) for GET /api/market?page_copy=latest."""
    try:
        record = json.loads(db.meta(META_KEY) or "null")
    except ValueError:
        record = None
    if not isinstance(record, dict):
        return {"error": "no copy has been sent yet"}, 404
    return record, 200


def fetch(url, token, get=None):
    """(record, "") from the endpoint, or (None, why): "none" before the first copy, else a short reason."""
    if get is None:
        import requests
        get = requests.get
    try:
        r = get(url, params={"page_copy": "latest"}, headers={"Authorization": f"Bearer {token}"}, timeout=30)
        if r.status_code == 404:
            return None, "none"
        if r.status_code != 200:
            return None, f"the server answered {r.status_code}"
        record = r.json()
        open_copy(record)
        return record, ""
    except (KeyError, TypeError, AttributeError, ValueError):
        return None, "the stored copy can't be read"
    except Exception as e:
        return None, type(e).__name__


_POLICY = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline' https://fonts.googleapis.com; "
           "font-src https://fonts.gstatic.com; img-src data:; form-action 'none'; base-uri 'none'")

# What claude.ai gives the page, for a page that only reads: its saved documents, by the few calls it makes. A write
# (a switch, a fold) lasts until the copy is closed; connectors are absent, and window.pageCopy tells the page to leave
# out Refresh. Inside a frame made from text a "#tab" link points at the app's address and would open the app in the
# frame, so those clicks set the hash by hand.
_STAND_IN = """(() => {
const docs = JSON.parse(document.getElementById("page-copy-data").textContent);
const shot = (path, d) => ({ id: path.split("/").pop(), exists: d !== undefined, metadata: { fromCache: false }, data: () => d === undefined ? undefined : structuredClone(d) });
const ask = (c, where = [], order = null, most = Infinity) => ({
  where: (k, op, v) => ask(c, [...where, [k, v]], order, most), orderBy: (k, way) => ask(c, where, [k, way], most), limit: n => ask(c, where, order, n),
  get: async () => {
    const hits = Object.entries(docs).filter(([p, d]) => p.startsWith(c + "/") && where.every(([k, v]) => d[k] === v));
    if (order) hits.sort(([, a], [, b]) => (a[order[0]] < b[order[0]] ? -1 : a[order[0]] > b[order[0]] ? 1 : 0) * (order[1] === "desc" ? -1 : 1));
    return { docs: hits.slice(0, most).map(([p, d]) => shot(p, d)) };
  } });
const db = { doc: p => ({ get: async () => shot(p, docs[p]), set: async d => { docs[p] = structuredClone(d); } }), collection: c => ask(c) };
window.pageCopy = true;
window.claude = { use: async name => name === "db" ? db : null };
addEventListener("click", e => { const a = e.target.closest?.('a[href^="#"]'); if (a) { e.preventDefault(); location.hash = a.getAttribute("href"); } }, true);
})();"""


def page_html(record):
    """The page's source with its data and the stand-in for claude.ai placed before its own first script."""
    page, docs = open_copy(record)
    data = json.dumps(docs, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    extra = (f'<meta http-equiv="Content-Security-Policy" content="{_POLICY}">'
             f'<script type="application/json" id="page-copy-data">{data}</script><script>{_STAND_IN}</script>')
    head = re.search(r"<head[^>]*>", page, re.I)
    at = head.end() if head else re.search(r"<!doctype html[^>]*>", page, re.I).end()
    return page[:at] + extra + page[at:]


def frame_html(record):
    """What the app hands to st.iframe: one full-size sandboxed frame holding the page."""
    inner = page_html(record).replace("&", "&amp;").replace("'", "&#39;")
    return ("<!DOCTYPE html><html><head><meta charset='utf-8'><style>html,body{margin:0;height:100%;overflow:hidden}"
            "iframe{display:block;border:0;width:100%;height:100%}</style></head><body>"
            "<iframe title='Scan matrix' sandbox='allow-scripts allow-popups allow-popups-to-escape-sandbox' "
            f"srcdoc='{inner}'></iframe></body></html>")
