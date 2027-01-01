"""The Scan matrix page's copy in the screener app (owner, 2027-01-01; page_copy.py).

The owner's page on claude.ai sends a copy of itself after each refresh; the connector stores it, the app draws it.

P1  check() takes a page with its saved documents and refuses everything else, each with its reason
P2  save() replaces the one stored copy, never with one that does not open; the SQL writes one key
P3  over real HTTP: the connector's save_page_copy and GET /api/market?page_copy=latest, both behind the token
P4  fetch() tells no copy, a refusal, an unreadable copy and a dead server apart
P5  the frame: sandboxed without allow-same-origin, its policy allows no connection, and a document's text can't end the script
P6  the app: sign-in first, then the copy with no data file read; the open tab kept; no copy, a failed read, missing secrets
"""

import base64
import gzip
import html
import http.server
import importlib.util
import json
import os
import re
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

fails = 0


def check(ok, label):
    global fails
    fails += not ok
    print("PASS" if ok else "FAIL", label)


for k in [k for k in os.environ if k.startswith("MARKET_")]:
    del os.environ[k]

import page_copy  # noqa: E402


def pack(data):
    return base64.b64encode(gzip.compress(data if isinstance(data, bytes) else data.encode(), mtime=0)).decode()


PAGE = "<!DOCTYPE html>\n<html><head><title>Invented page</title></head><body><a href='#two'>Two</a><p id='out'></p></body></html>"
EVIL = "</script><script>alert(1)</script> & ' \" <!-- \u2028"
DOCS = {"meta/latest": {"id": "abc123def", "slot": "a", "at": "2027-01-01T10:00:00Z"}, "latest/a-in": {"rows": [{"t": "ZED.NS", "n": EVIL}]},
        "days/in-2026-12-31": {"m": "in", "day": "2026-12-31"}, "settings/main": {"market": "in"}}


def sent(**kw):
    return {"id": "abc123def", "saved_at": "2027-01-01T10:00:00.000Z", "page": pack(PAGE), "data": pack(json.dumps(DOCS))} | kw


def refused(**kw):
    try:
        page_copy.check(sent(**kw))
    except ValueError as e:
        return str(e)
    return ""


# --- P1 -----------------------------------------------------------------------------------------------------------------
rec = page_copy.check(sent())
check(rec["saved_at"] == "2027-01-01T10:00:00+00:00" and rec["page"] == pack(PAGE) and set(rec) == {"id", "saved_at", "received_at", "page", "data"}
      and page_copy.open_copy(rec) == (PAGE, DOCS), "P1: a page and its documents come back exactly")
bad = {"no page": ({"page": ""}, "pass page and data"), "page as a list": ({"page": [1]}, "pass page and data"),
       "not base64": ({"page": "<html>"}, "page is not base64 gzip"), "base64 but not gzip": ({"data": base64.b64encode(b"x" * 50).decode()}, "data is not base64 gzip"),
       "cut short": ({"data": base64.b64encode(gzip.compress(os.urandom(4000))[:2000]).decode()}, "data is cut short"),
       "not a page": ({"page": pack("hello")}, "not an HTML document"), "not text": ({"page": pack(b"\xff\xfe\x00")}, "not valid text"),
       "not JSON": ({"data": pack("{")}, "not JSON"), "a list": ({"data": pack("[]")}, "documents by path"),
       "a path outside the page's": ({"data": pack(json.dumps(DOCS | {"other/x": {}}))}, "documents by path"),
       "a path that climbs": ({"data": pack(json.dumps(DOCS | {"days/../x": {}}))}, "documents by path"),
       "a document that is text": ({"data": pack(json.dumps(DOCS | {"days/x": "y"}))}, "documents by path"),
       "no saved refresh": ({"data": pack(json.dumps({"settings/main": {}}))}, "no saved refresh"),
       "no id": ({"id": None}, "pass id"), "a strange id": ({"id": "a b'; --"}, "pass id"),
       "no time": ({"saved_at": None}, "pass saved_at"), "a time with no zone": ({"saved_at": "2027-01-01T10:00:00"}, "time zone"),
       "too much to send": ({"page": "A" * (page_copy.MAX_SENT + 4)}, "too large"),
       "a small file that unpacks to too much": ({"data": pack(b" " * (page_copy.MAX_OPENED + 10))}, "too large")}
got = {k: refused(**kw) for k, (kw, _) in bad.items()}
check(all(want in got[k] for k, (_, want) in bad.items()), f"P1: refused with its reason: {[k for k, (_, w) in bad.items() if w not in got[k]] or 'all ' + str(len(bad))}")


# --- P2 -----------------------------------------------------------------------------------------------------------------
class FakeDB:
    store = {}

    def meta(self, key):
        return self.store.get(key)

    def save_meta(self, key, value):
        self.store[key] = value

    def calc_settings(self):
        raise AssertionError("a copy needs no settings")

    def close(self):
        pass


db = FakeDB()
check(page_copy.response(db) == ({"error": "no copy has been sent yet"}, 404), "P2: nothing stored is a 404")
reply, err = page_copy.save(db, sent())
check(not err and reply["saved"] is True and reply["id"] == "abc123def" and list(db.store) == ["page_copy"], f"P2: saved under one key: {reply}")
before = db.store["page_copy"]
reply, err = page_copy.save(db, sent(page=pack("junk")))
check(err and "not an HTML" in reply["error"] and db.store["page_copy"] == before, "P2: a copy that does not open never replaces one that does")
page_copy.save(db, sent(id="newer123"))
check(page_copy.response(db)[0]["id"] == "newer123", "P2: the next copy replaces it")
db.store["page_copy"] = "{broken"
check(page_copy.response(db)[1] == 404, "P2: a stored value that is not JSON reads as no copy")

import market_lookup  # noqa: E402


class Cur:
    log = []
    description = [("value",)]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=()):
        self.log.append((sql, params))

    def fetchall(self):
        return [("stored",)]


real = market_lookup.MarketDB(type("Conn", (), {"cursor": lambda self: Cur()})())
real.save_meta("page_copy", "v")
check(real.meta("page_copy") == "stored" and Cur.log[0][1] == ("page_copy", "v") and "ON CONFLICT (key) DO UPDATE SET value = excluded.value" in Cur.log[0][0]
      and Cur.log[1] == ("SELECT value FROM kg_market_meta WHERE key = %s", ("page_copy",)), "P2: MarketDB replaces and reads one kg_market_meta row, by parameters")


# --- P3 -----------------------------------------------------------------------------------------------------------------
def load(name, path):
    spec = importlib.util.spec_from_file_location(name, REPO / path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


api, mcp = load("api_market_copy", "api/market.py"), load("api_mcp_copy", "api/mcp.py")
os.environ["MARKET_API_TOKEN"] = "tok-test"
FakeDB.store = {}
market_lookup.MarketDB.from_env = classmethod(lambda cls: (FakeDB(), ""))


def serve(handler):
    quiet = type("Quiet", (handler,), {"log_message": lambda *a: None})
    s = http.server.HTTPServer(("127.0.0.1", 0), quiet)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{s.server_address[1]}"


AT, MCP = serve(api.handler), serve(mcp.handler)


def http_call(url, body=None, token="tok-test"):
    req = urllib.request.Request(url, data=None if body is None else json.dumps(body).encode(), headers={"Authorization": f"Bearer {token}"} if token else {})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def tool(args, path="/mcp/tok-test"):
    return http_call(MCP + path, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "save_page_copy", "arguments": args}}, token=None)


check(http_call(AT + "/api/market?page_copy=latest")[0] == 404, "P3: 404 before the first copy")
check(tool(sent(), "/mcp/wrong")[0] == 401 and FakeDB.store == {} and http_call(AT + "/api/market?page_copy=latest", token="wrong")[0] == 401,
      "P3: both ends need the token")
code, body = tool(sent())
check(code == 200 and body["result"]["isError"] is False and body["result"]["structuredContent"]["saved"] is True, f"P3: the page's call is answered with saved: {str(body)[:160]}")
code, body = http_call(AT + "/api/market?page_copy=latest")
check(code == 200 and page_copy.open_copy(body) == (PAGE, DOCS), "P3: the endpoint hands the app the same page and documents")
code, body = tool(sent(data="x"))
check(body["result"]["isError"] is True and "data" in body["result"]["content"][0]["text"] and page_copy.open_copy(json.loads(FakeDB.store["page_copy"])) == (PAGE, DOCS),
      "P3: a bad send is a tool error and leaves the stored copy")
spec = next(t for t in mcp.TOOLS if t["name"] == "save_page_copy")
check(spec["annotations"]["readOnlyHint"] is False and [t["name"] for t in mcp.TOOLS if not t["annotations"].get("readOnlyHint")] == ["save_page_copy"]
      and "Never call it from a chat" in spec["description"], "P3: the connector's one write says so")
market_lookup.MarketDB.from_env = classmethod(lambda cls: (None, "database unavailable (OperationalError)"))
check(http_call(AT + "/api/market?page_copy=latest")[0] == 503 and "not reachable" in tool(sent())[1]["result"]["content"][0]["text"], "P3: no database is said, at both ends")
market_lookup.MarketDB.from_env = classmethod(lambda cls: (FakeDB(), ""))


# --- P4 -----------------------------------------------------------------------------------------------------------------
class Answer:
    def __init__(self, status, body):
        self.status_code, self.body = status, body

    def json(self):
        if isinstance(self.body, Exception):
            raise self.body
        return self.body


def boom(*a, **kw):
    raise ConnectionError("https://secret-host.example")


asked = []
good = page_copy.fetch("https://x.example/api/market", "t", get=lambda url, **kw: asked.append((url, kw)) or Answer(200, rec))
check(good == (rec, "") and asked[0][1]["params"] == {"page_copy": "latest"} and asked[0][1]["headers"] == {"Authorization": "Bearer t"} and asked[0][1]["timeout"],
      "P4: one read, with the token in the header and a time limit")
why = [page_copy.fetch("u", "t", get=g)[1] for g in (lambda *a, **k: Answer(404, {}), lambda *a, **k: Answer(401, {}), lambda *a, **k: Answer(200, {"page": "x"}),
                                                     lambda *a, **k: Answer(200, None), lambda *a, **k: Answer(200, ValueError("no")), boom)]
check(why == ["none", "the server answered 401"] + ["the stored copy can't be read"] * 3 + ["ConnectionError"], f"P4: each failure is its own, and no address is shown: {why}")

# --- P5 -----------------------------------------------------------------------------------------------------------------
frame = page_copy.frame_html(rec)
box = re.search(r"<iframe title='Scan matrix' sandbox='([^']*)' srcdoc='([^']*)'></iframe></body></html>$", frame)
check(box is not None and box[1].split() == ["allow-scripts", "allow-popups", "allow-popups-to-escape-sandbox"], "P5: one frame, sandboxed, and not on the app's origin")
inner = html.unescape(box[2])
check(inner == page_copy.page_html(rec) and inner.startswith("<!DOCTYPE html>\n<html><head><meta http-equiv=\"Content-Security-Policy\"")
      and inner.endswith(PAGE.split("<head>")[1]), "P5: the page is whole, with the policy first in its head")
policy = re.search(r'Content-Security-Policy" content="([^"]*)"', inner)[1]
check("default-src 'none'" in policy and "connect-src" not in policy and "form-action 'none'" in policy and "https:" not in policy.split("script-src")[1].split(";")[0],
      "P5: it may load fonts and its own scripts, and connect to nothing")
blob = re.search(r'id="page-copy-data">(.*?)</script>', inner, re.S)[1]
check("<" not in blob and json.loads(blob) == DOCS, "P5: a document's text cannot end the script it sits in, and is unchanged")
check(page_copy.page_html(rec | {"page": pack("<!doctype html><p>no head</p>")}).startswith("<!doctype html><meta http-equiv"), "P5: a page without a head still gets the policy first")

# --- P6 -----------------------------------------------------------------------------------------------------------------
from streamlit.testing.v1 import AppTest  # noqa: E402

for k in ("DATA_REPO_TOKEN", "GITHUB_TOKEN", "DISCORD_WEBHOOK_URL", "GEMINI_API_KEY"):
    os.environ[k] = ""
os.environ.update(SKIP_GITHUB_PULL="1", MARKET_API_URL="https://x.example/api/market")
import stock_data  # noqa: E402

loads = []
for name in ("load_data_snapshot", "load_watchlists", "load_settings"):
    setattr(stock_data, name, lambda *a, _n=name, **k: loads.append(_n) or sys.exit("loaded"))
reads = []


def app(answer, signed_in=True):
    page_copy.fetch = lambda url, token: reads.append((url, token)) or answer
    at = AppTest.from_file(str(REPO / "app.py"), default_timeout=120)
    at.query_params["view"] = "Scan matrix"
    at.secrets["AUTH_USERNAME"], at.secrets["AUTH_PASSWORD"] = "owner", "pw-test"
    if signed_in:
        at.session_state["authenticated"] = True
    at.session_state["main_tabs"] = "News"
    return at.run()


def walk(block):
    for child in getattr(block, "children", {}).values():
        yield child
        yield from walk(child)


at = app((rec, ""), signed_in=False)
check(not at.exception and [s.value for s in at.subheader] == ["Sign in"] and not [n for n in walk(at.main) if n.type == "iframe"] and not reads,
      "P6: without signing in there is the sign-in form, and the copy is not even fetched")
at = app((rec, ""))
shown = [n for n in walk(at.main) if n.type == "iframe"]
check(not at.exception and len(shown) == 1 and not loads and reads == [("https://x.example/api/market", "tok-test")], f"P6: the copy is drawn and no data file is read: {[n.type for n in walk(at.main)]} {loads}")
check(at.session_state["main_tabs"] == "News", "P6: the screener's open tab is kept while the copy is shown")
at = app((None, "none"))
check(not at.exception and "No copy has arrived yet" in at.info[0].value and at.button(key="page_copy_again") is not None, "P6: before the first copy it says what to do")
at = app((None, "the server answered 503"))
check("the server answered 503" in at.info[0].value, "P6: a failed read says why")
del os.environ["MARKET_API_URL"]
n = len(reads)
at = app((rec, ""))
check("add MARKET_API_URL and MARKET_API_TOKEN" in at.info[0].value and len(reads) == n, "P6: without the secrets it names them and asks nothing")

print(f"FAILURES: {fails}")
sys.exit(1 if fails else 0)
