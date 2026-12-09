#!/usr/bin/env python3
"""Check a Sage chat host against the embed contract (docs/contracts/embed.md).

Run it against your own host, signed in as a test person:

    HOST_COOKIE='sid=...' HOST_CSRF='...' python3 check.py \\
        --page http://localhost:8097/ --ticket /sage/ticket --mcp /sage/mcp \\
        --apply /sage/apply --transcript /sage/transcript --aiui http://localhost:8191 \\
        --read-tool get_note --write-tool propose_note_text --write-args '{"text": "Checked."}'

Endpoint paths are read against the page's address. The cookie and the CSRF
token come from the environment and are never printed. Each check prints PASS,
FAIL or SKIP and one line why. The exit code is 1 when any check fails.

--sink with SINK_SECRET in the environment checks the host's sink refuses
unsigned and wrongly signed events. --sink-write also sends one signed test
event twice; it files a test lead, so point it at a test host only.

No dependencies: Python 3.9 or later.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlsplit

TICKET = re.compile(r"\bst_[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{8,}")
SCRIPT = re.compile(r"<script\b[^>]*\bdata-site=[^>]*>", re.I)
results: list[tuple[str, str, str]] = []


class NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect to a sign-in page is a refusal, not an answer: never follow it."""

    def redirect_request(self, *args, **kwargs):
        return None


OPENER = urllib.request.build_opener(NoRedirect)


def call(method: str, url: str, body=None, headers=None, raw: bytes | None = None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    sent = urllib.request.Request(url, data=data, method=method,
                                  headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with OPENER.open(sent, timeout=15) as answer:  # nosec B310 — addresses the person running it gave
            return answer.status, answer.read(), answer.headers
    except urllib.error.HTTPError as error:
        return error.code, error.read(), error.headers


def as_json(raw: bytes):
    try:
        return json.loads(raw or b"null")
    except ValueError:
        return None


def report(check: str, state: str, why: str) -> None:
    results.append((check, state, why))
    print(f"{state:4}  {check}: {why}")


def attribute(tag: str, name: str) -> str:
    found = re.search(rf'\b{name}="([^"]*)"', tag)
    return found.group(1).replace("&amp;", "&").replace("&quot;", '"') if found else ""


def sri(raw: bytes) -> str:
    return "sha384-" + base64.b64encode(hashlib.sha384(raw).digest()).decode()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--page", required=True, help="a signed-in page that carries the loader and a subject marker")
    for name in ("ticket", "mcp", "apply"):
        parser.add_argument(f"--{name}", required=True, help=f"the host's {name} endpoint")
    parser.add_argument("--transcript", help="the host's transcript endpoint, when it keeps transcripts")
    parser.add_argument("--aiui", help="the AI-UI box, to read a ticket's subject and check the frame")
    parser.add_argument("--read-tool", help="a read tool the test person may call")
    parser.add_argument("--read-args", default="{}", help="its arguments, as JSON")
    parser.add_argument("--write-tool", help="a tool that writes, which must answer with a card")
    parser.add_argument("--write-args", default="{}", help="its arguments, as JSON")
    parser.add_argument("--sink", help="the host's sink address")
    parser.add_argument("--sink-write", action="store_true", help="also send one signed test event twice")
    args = parser.parse_args()

    cookie, csrf = os.environ.get("HOST_COOKIE", ""), os.environ.get("HOST_CSRF", "")
    if not cookie:
        print("Set HOST_COOKIE to a test person's session cookie (and HOST_CSRF to their CSRF token).")
        return 2
    origin = "{0.scheme}://{0.netloc}".format(urlsplit(args.page))
    urls = {name: urljoin(args.page, getattr(args, name)) for name in ("ticket", "mcp", "apply", "transcript")
            if getattr(args, name)}

    def me(*, session=True, token=True, site="same-origin") -> dict:
        headers = {"Sec-Fetch-Site": site, "Origin": origin, "Referer": args.page}
        if session:
            headers["Cookie"] = cookie
        if token:
            headers["X-CSRFToken"] = csrf
        return headers

    status, raw, headers = call("GET", args.page, headers={"Cookie": cookie})
    if status != 200:
        print(f"The page answered {status}; is HOST_COOKIE a live session?")
        return 2
    html = raw.decode("utf-8", "replace")
    found = re.search(r'data-sage-subject="([^"]+)"', html)
    mark = found.group(1).replace("&amp;", "&") if found else ""
    ref = (re.search(r'data-sage-subject-ref="([^"]*)"', html) or [None, ""])[1]
    tag = (SCRIPT.search(html) or [""])[0]
    site = attribute(tag, "data-site")

    # ---- host 1: the loader ----
    src = urljoin(args.page, attribute(tag, "src")) if tag else ""
    if not tag:
        report("host 1 loader", "FAIL", "no script tag with data-site on the page")
    elif not args.aiui:
        report("host 1 loader", "SKIP", "give --aiui to compare the page's loader with the stock one")
    else:
        stock = call("GET", args.aiui.rstrip("/") + "/embed/v1/loader.js")[1]
        if urlsplit(src).netloc == urlsplit(args.page).netloc:
            mine = call("GET", src, headers={"Cookie": cookie})[1]
            same = hashlib.sha384(mine).digest() == hashlib.sha384(stock).digest()
            report("host 1 loader", "PASS" if same else "SKIP",
                   "a same-origin copy of the stock loader" if same
                   else "a changed loader: test hello and the real-click rule in a browser")
        elif not attribute(tag, "integrity"):
            report("host 1 loader", "FAIL", "a loader from another origin needs an integrity value; paste the Sites page's snippet")
        else:
            pinned = call("GET", src)[1]
            ok = attribute(tag, "integrity") == sri(pinned) == sri(stock)
            report("host 1 loader", "PASS" if ok else "FAIL",
                   "the pinned stock loader with its integrity value" if ok
                   else "the integrity value does not match the stock loader; paste the Sites page's snippet again")

    def tool(name: str, arguments: dict, method: str = "tools/call") -> dict:
        message = {"jsonrpc": "2.0", "id": 5, "method": method,
                   "params": {"name": name, "arguments": arguments, "_meta": {"sage.is/subject": mark,
                                                                            "sage.is/conversation": "c_conformance"}}}
        return as_json(call("POST", urls["mcp"], message, me())[1]) or {}

    def refused(answer: dict) -> bool:
        return "error" in answer or bool((answer.get("result") or {}).get("isError"))

    def fresh_card() -> str | None:
        if not args.write_tool:
            return None
        answer = tool(args.write_tool, json.loads(args.write_args))
        block = ((answer.get("result") or {}).get("_meta") or {}).get("sage.is/block") or {}
        return str(block["id"]) if block.get("type") == "card" and block.get("id") is not None else None

    # ---- host 3: every endpoint refuses what it should ----
    bodies = {
        "ticket": {"subject": mark, "conversation": "c_conformance"},
        "mcp": {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": args.read_tool or "get", "arguments": json.loads(args.read_args),
                           "_meta": {"sage.is/subject": mark}}},
        "transcript": {"conversation": "c_conformance", "subject": mark,
                       "turn": {"at": "2026-01-01T00:00:00Z", "user": "conformance", "assistant": "conformance"}},
    }
    for name, url in urls.items():
        let_in = []
        for case, headers in (("no session", me(session=False)), ("no CSRF token", me(token=False)),
                              ("another site", me(site="cross-site"))):
            body = {"proposal": fresh_card() or "0", "action": "dismiss"} if name == "apply" else bodies[name]
            got = call("POST", url, body, headers)[0]
            if got < 300:
                let_in.append(f"{case} ({got})")
        report(f"host 3 {name} endpoint", "FAIL" if let_in else "PASS",
               "let in: " + ", ".join(let_in) if let_in else "refuses no session, no CSRF token and another site")

    # ---- host 4: a marker the host signed, and only that ----
    status, raw, headers = call("POST", urls["ticket"], bodies["ticket"], me())
    minted = as_json(raw) or {}
    ticket = minted.get("ticket") if isinstance(minted, dict) else None
    cookies = " ".join(headers.get_all("Set-Cookie") or []) if headers else ""
    if status != 200 or not isinstance(ticket, str) or not ticket.startswith("st_"):
        report("host 4 ticket", "FAIL", f"the page's own marker did not mint a ticket ({status})")
    else:
        report("host 4 ticket", "PASS", "the page's own marker mints a ticket")

    def subject_of(token: str) -> str | None:
        if not args.aiui:
            return None
        seen = as_json(call("GET", args.aiui.rstrip("/") + "/api/embed/v1/session",
                            headers={"Authorization": "Bearer " + token})[1]) or {}
        return ((seen.get("subject") or {}).get("ref")) if isinstance(seen, dict) else None

    if ticket and ref and args.aiui:
        got = subject_of(ticket)
        report("host 4 subject", "PASS" if got == ref else "FAIL", f"the ticket's subject is {got!r}, the page's is {ref!r}")
    forged = mark[:-1] + ("0" if mark[-1:] != "0" else "1") if mark else "lead:1.forged"
    status, raw, _ = call("POST", urls["ticket"], {"subject": forged, "conversation": "c_conformance"}, me())
    other = (as_json(raw) or {}).get("ticket") if status == 200 else None
    if status >= 400:
        report("host 4 forged marker", "PASS", f"an altered marker is refused ({status})")
    elif other and args.aiui and ref:
        got = subject_of(other)
        report("host 4 forged marker", "FAIL" if got == ref else "PASS",
               "an altered marker still names the page's record" if got == ref else "an altered marker names no record")
    else:
        report("host 4 forged marker", "SKIP", "an altered marker minted a ticket; give --aiui to read its subject")

    # ---- host 2: no ticket in a URL, in storage or in a cookie ----
    leaked = TICKET.search(html) or TICKET.search(cookies)
    report("host 2 no ticket in the page", "FAIL" if leaked else "PASS",
           "a ticket shows in the page or a cookie" if leaked else "no ticket in the page or its cookies")

    # ---- host 5: tools ----
    report("host 5 unknown tool", "PASS" if refused(tool("sage_conformance_no_such_tool", {})) else "FAIL",
           "a tool the person has no right to is refused")
    report("host 5 only tools/call", "PASS" if refused(tool("", {}, method="tools/list")) else "FAIL",
           "every other MCP method is refused on the relay")
    if args.read_tool:
        answer = tool(args.read_tool, json.loads(args.read_args))
        report("host 5 read", "FAIL" if refused(answer) else "PASS", f"{args.read_tool} answers")
    card = None
    if args.write_tool:
        card = fresh_card()
        report("host 5 write", "PASS" if card else "FAIL",
               "a write answers with a card and runs nothing" if card else "a write did not answer with a card")
    else:
        report("host 5 write", "SKIP", "give --write-tool to check a write answers with a card")

    # ---- host 6: a card works once ----
    if card:
        first = call("POST", urls["apply"], {"proposal": card, "action": "dismiss"}, me())
        after = call("POST", urls["apply"], {"proposal": card, "action": "apply"}, me())
        state = (as_json(after[1]) or {}).get("state")
        ok = first[0] < 300 and (as_json(first[1]) or {}).get("state") == "dismissed" and not (after[0] < 300 and state == "applied")
        report("host 6 once", "PASS" if ok else "FAIL",
               "a dismissed card cannot be applied" if ok else f"dismiss then apply answered {first[0]}, then {after[0]} {state!r}")
    nobody = call("POST", urls["apply"], {"proposal": "999999999", "action": "apply"}, me())[0]
    report("host 6 unknown card", "PASS" if nobody >= 400 else "FAIL", f"a card that does not exist answers {nobody}")
    report("host 6 real click", "SKIP", "the stock loader applies only on a real click; test a changed loader in a browser")

    # ---- host 7: the sink ----
    secret = os.environ.get("SINK_SECRET", "")
    if args.sink and secret:
        event = {"id": "conformance-" + secrets.token_hex(8), "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                 "type": "form.submitted", "site": site or "conformance", "agent": "conformance", "form": "contact",
                 "actor": "visitor:conformance", "conversation": "c_conformance", "page": args.page, "ask_mode": "never",
                 "fields": {"name": "Conformance Check", "email": "conformance@example.invalid"},
                 "consent": {"text": "A conformance test.", "given": True,
                             "sha256": hashlib.sha256(b"A conformance test.").hexdigest()}}
        raw = json.dumps(event).encode()
        signed = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        unsigned = call("POST", args.sink, raw=raw)[0]
        wrong = call("POST", args.sink, raw=raw, headers={"X-Sage-Signature": "sha256=" + "0" * 64})[0]
        report("host 7 sink signature", "PASS" if unsigned >= 400 and wrong >= 400 else "FAIL",
               f"unsigned answers {unsigned}, a wrong signature {wrong}")
        if args.sink_write:
            one = call("POST", args.sink, raw=raw, headers={"X-Sage-Signature": signed})
            two = call("POST", args.sink, raw=raw, headers={"X-Sage-Signature": signed})
            ok = one[0] < 300 and two[0] < 300 and as_json(one[1]) == as_json(two[1])
            report("host 7 sink repeat", "PASS" if ok else "FAIL",
                   "a repeat answers as the first and writes nothing new" if ok else f"answers {one[0]}, then {two[0]}, and differ")
    else:
        report("host 7 sink", "SKIP", "give --sink and SINK_SECRET to check the sink")

    # ---- AI-UI's side, when it is reachable ----
    if args.aiui and ticket:
        elsewhere = call("GET", args.aiui.rstrip("/") + "/api/v1/auths/", headers={"Authorization": "Bearer " + ticket})[0]
        report("aiui 1 ticket elsewhere", "PASS" if elsewhere >= 400 else "FAIL", f"a ticket on a login route answers {elsewhere}")
        _, _, framed = call("GET", f"{args.aiui.rstrip('/')}/embed/v1/chat?site={site}")
        policy = (framed.get("Content-Security-Policy") or "") if framed else ""
        ancestors = (re.search(r"frame-ancestors ([^;]*)", policy) or [None, ""])[1].split()
        ok = origin in ancestors and "*" not in ancestors
        report("aiui 3 frame", "PASS" if ok else "FAIL", f"the frame may be framed by {' '.join(ancestors) or 'nothing'}")

    failed = [check for check, state, _ in results if state == "FAIL"]
    print(f"\n{len(results) - len(failed)} of {len(results)} passed or skipped; {len(failed)} failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
