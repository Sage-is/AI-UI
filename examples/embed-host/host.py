#!/usr/bin/env python3
"""A small host for the Sage chat: one page, one read tool, one card.

It does what docs/contracts/embed.md asks of a host, in one file with no
dependencies. The sign-in is a stand-in for your own; keep the rest.

    SAGE_AIUI=http://localhost:8191 SAGE_SITE=example-host SAGE_AGENT=team \\
        python3 host.py

The site's secret (``ss_<site>.<secret>``) comes from ``SAGE_SITE_SECRET`` in
the environment and is never logged. Open http://localhost:8097/ and sign in.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.request
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

AIUI = os.environ.get("SAGE_AIUI", "http://localhost:8191").rstrip("/")  # as this server reaches it
AIUI_PUBLIC = os.environ.get("SAGE_AIUI_PUBLIC", AIUI).rstrip("/")  # as browsers reach it
SITE = os.environ.get("SAGE_SITE", "example-host")
AGENT = os.environ.get("SAGE_AGENT", "")
PORT = int(os.environ.get("HOST_PORT", "8097"))
ORIGIN = os.environ.get("HOST_ORIGIN", f"http://localhost:{PORT}")
MAX_BODY = 64 * 1024
PROPOSAL_SECONDS = 3600

MARK_KEY = secrets.token_bytes(32)  # signs page markers; a real host keeps one key across restarts
NOTES = {1: "Call the plumber about the kitchen tap."}
SESSIONS: dict[str, dict] = {}  # session id: the person and their CSRF token
PROPOSALS: dict[str, dict] = {}
TRANSCRIPTS: dict[tuple, list] = {}
LOCK = threading.Lock()

READ = {
    "name": "get_note",
    "title": "Read the note",
    "description": "Read the note on this page.",
    "inputSchema": {"type": "object", "properties": {}, "required": []},
    "annotations": {"readOnlyHint": True},
}
WRITE = {
    "name": "propose_note_text",
    "title": "Propose new words for the note",
    "description": "Propose new words for the note on this page. Nothing changes until the person taps Apply.",
    "inputSchema": {"type": "object", "properties": {"text": {"type": "string", "maxLength": 500}}, "required": ["text"]},
    "annotations": {"readOnlyHint": False},
}
TOOLS = [WRITE, READ]


class Refusal(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


# ---- the loader, pinned by its bytes ----


def pinned_loader() -> tuple[str, str]:
    """The versioned loader address and its integrity value. A production host
    pastes both from AI-UI's Sites page instead of trusting the first fetch."""
    with urllib.request.urlopen(AIUI + "/embed/v1/loader.js", timeout=10) as answer:  # nosec B310 — the box's own address
        digest = hashlib.sha384(answer.read())
    return (f"{AIUI_PUBLIC}/embed/v1/loader-{digest.hexdigest()[:16]}.js",
            "sha384-" + base64.b64encode(digest.digest()).decode())


# ---- what the person is looking at ----


def marker(ref: str) -> str:
    return ref + "." + hmac.new(MARK_KEY, ref.encode(), hashlib.sha256).hexdigest()[:24]


def note_of(value) -> int | None:
    """The note a signed marker names, or None for a forged or altered one."""
    ref, _, sign = str(value or "").rpartition(".")
    good = hmac.new(MARK_KEY, ref.encode(), hashlib.sha256).hexdigest()[:24]
    if not ref.startswith("note:") or not hmac.compare_digest(sign, good):
        return None
    note = int(ref[5:]) if ref[5:].isdigit() else None
    return note if note in NOTES else None


# ---- the four endpoints ----


def ticket(person: str, body: dict) -> tuple[int, dict]:
    note = note_of(body.get("subject"))
    if note is None:
        raise Refusal(403, "That page marker is not ours")
    mint = {
        "agent": AGENT,
        "actor": f"user:{person}",
        "origin": ORIGIN,
        "subject": {"ref": f"note:{note}", "title": f"Note {note}",
                    "card": f"Note {note} has {len(NOTES[note].split())} words."},
        "tools": TOOLS,
        "ui": ["highlight"],
        "transcript": "host",
        "privacy": {"values": [person]},
    }
    conversation = body.get("conversation")
    if isinstance(conversation, str) and conversation:
        mint["conversation"] = conversation
    sent = urllib.request.Request(
        AIUI + "/api/embed/v1/tickets", data=json.dumps(mint).encode(), method="POST",
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + os.environ.get("SAGE_SITE_SECRET", "")},
    )
    try:
        with urllib.request.urlopen(sent, timeout=10) as answer:  # nosec B310 — the box's own address
            got = json.load(answer)
    except urllib.error.HTTPError as error:
        raise Refusal(502, f"AI-UI refused the ticket ({error.code})")
    return 200, {"ticket": got["ticket"], "expires_at": got["expires_at"]}


def _result(msg_id, text: str, *, error: bool = False, meta: dict | None = None) -> dict:
    result = {"content": [{"type": "text", "text": text}], "isError": error}
    if meta:
        result["_meta"] = meta
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _error(msg_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def mcp(person: str, body: dict) -> tuple[int, dict]:
    msg_id = body.get("id")
    if body.get("method") != "tools/call":
        return 200, _error(msg_id, -32601, "Only tools/call crosses the relay")
    params = body.get("params") if isinstance(body.get("params"), dict) else {}
    meta = params.get("_meta") if isinstance(params.get("_meta"), dict) else {}
    args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
    note = note_of(meta.get("sage.is/subject"))  # the loader adds the page's marker; the model cannot choose a note
    if note is None:
        return 200, _error(msg_id, -32602, "This page has no note")
    if params.get("name") == READ["name"]:
        return 200, _result(msg_id, NOTES[note])
    if params.get("name") == WRITE["name"]:
        text = str(args.get("text") or "").strip()[:500]
        if not text:
            return 200, _result(msg_id, "The new words are empty.", error=True)
        with LOCK:
            pid = str(len(PROPOSALS) + 1)
            PROPOSALS[pid] = {"note": note, "text": text, "person": person, "state": "open",
                              "ends": time.time() + PROPOSAL_SECONDS}
        card = {
            "type": "card", "id": pid, "title": f"New words for note {note}",
            "summary": f"Note {note} would read: {text}",  # this host's words, drawn by the loader in this page
            "lines": [{"label": "Note", "value": str(note)}],
            "warning": "The chat wrote these words.",
            "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(PROPOSALS[pid]["ends"])),
            "text": f"Proposal {pid} is waiting for the person's tap.",
        }
        words = f"Proposal {pid} is waiting for the person's tap. Nothing has changed yet."
        return 200, _result(msg_id, words, meta={"sage.is/block": card})
    return 200, _error(msg_id, -32602, f"This host has no tool {params.get('name')!r}")


def apply(person: str, body: dict) -> tuple[int, dict]:
    pid, action = str(body.get("proposal") or ""), body.get("action")
    if action not in ("apply", "dismiss"):
        raise Refusal(422, "action is apply or dismiss")
    with LOCK:
        proposal = PROPOSALS.get(pid)
        if proposal is None or proposal["person"] != person:
            raise Refusal(404, "No such proposal")
        if proposal["state"] == "open" and time.time() > proposal["ends"]:
            proposal["state"] = "expired"
        if proposal["state"] != "open":  # each card works once
            return 409, {"state": proposal["state"], "summary": f"Already {proposal['state']}.",
                         "detail": f"This proposal is already {proposal['state']}."}
        if action == "apply":
            NOTES[proposal["note"]] = proposal["text"]
            proposal["state"], summary = "applied", f"Note {proposal['note']} now reads: {proposal['text']}"
        else:
            proposal["state"], summary = "dismissed", "Dismissed. Nothing changed."
    return 200, {"state": proposal["state"], "summary": summary}


def transcript(person: str, body: dict) -> tuple[int, dict | None]:
    conversation, turn = str(body.get("conversation") or "")[:64], body.get("turn")
    if not conversation or not isinstance(turn, dict):
        raise Refusal(422, "A transcript needs its conversation and its turn")
    kept = {key: str(turn.get(key) or "")[:8000] for key in ("at", "user", "assistant")}
    with LOCK:  # words only; a real host files them with its records
        TRANSCRIPTS.setdefault((person, conversation), []).append(kept)
    return 204, None


ENDPOINTS = {"/sage/ticket": ticket, "/sage/mcp": mcp, "/sage/apply": apply, "/sage/transcript": transcript}


# ---- the page ----


def page(session: dict | None) -> str:
    if session is None:
        main = ('<p>This example signs in one demo person, with no password.</p>'
                '<form method="post" action="/signin"><button>Sign in as the demo person</button></form>')
        script = ""
    else:
        main = (f'<article data-sage-subject="{html.escape(marker("note:1"))}" data-sage-subject-ref="note:1" '
                f'data-sage-subject-title="Note 1"><h2>Note 1</h2><p data-ref="note:1">{html.escape(NOTES[1])}</p></article>')
        src, integrity = LOADER
        script = (f'<script src="{src}" integrity="{integrity}" crossorigin="anonymous" data-site="{html.escape(SITE)}" '
                  f'data-agent="{html.escape(AGENT)}" data-ticket-url="/sage/ticket" data-mcp-url="/sage/mcp" '
                  f'data-apply-url="/sage/apply" data-transcript-url="/sage/transcript" '
                  f'data-csrf="{session["csrf"]}" defer></script>')
    return (f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>An example host</title>'
            f'<meta name="viewport" content="width=device-width, initial-scale=1"></head>'
            f'<body><h1>An example host</h1><main>{main}</main>{script}</body></html>')


class Host(BaseHTTPRequestHandler):
    def log_message(self, *args):  # no paths with tokens, no bodies
        pass

    def session(self) -> tuple[str, dict | None]:
        jar = SimpleCookie(self.headers.get("Cookie", ""))
        sid = jar["sid"].value if "sid" in jar else ""
        return sid, SESSIONS.get(sid)

    def answer(self, status: int, body: bytes = b"", kind: str = "application/json", headers: tuple = ()):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path != "/":
            return self.answer(404, b'{"detail": "Not found"}')
        self.answer(200, page(self.session()[1]).encode(), "text/html; charset=utf-8")

    def do_POST(self):
        if self.path == "/signin":
            if self.headers.get("Sec-Fetch-Site") not in ("same-origin", None):
                return self.answer(403, b'{"detail": "Sign in from this site"}')
            sid = secrets.token_urlsafe(24)
            SESSIONS[sid] = {"person": "demo", "csrf": secrets.token_urlsafe(24)}
            cookie = f"sid={sid}; Path=/; HttpOnly; SameSite=Lax"
            return self.answer(303, b"", headers=(("Set-Cookie", cookie), ("Location", "/")))
        handler = ENDPOINTS.get(self.path)
        if handler is None:
            return self.answer(404, b'{"detail": "Not found"}')
        try:
            status, data = handler(*self.guard())
        except Refusal as refusal:
            status, data = refusal.status, {"detail": refusal.detail}
        self.answer(status, b"" if data is None else json.dumps(data).encode())

    def guard(self) -> tuple[str, dict]:
        """Every endpoint: this site's own page, a signed-in person, their CSRF token, a small JSON body."""
        if self.headers.get("Sec-Fetch-Site") != "same-origin":
            raise Refusal(403, "Only this site's own pages may call this")
        _, session = self.session()
        if session is None:
            raise Refusal(401, "Sign in first")
        if not hmac.compare_digest(self.headers.get("X-CSRFToken", ""), session["csrf"]):
            raise Refusal(403, "Missing or wrong CSRF token")
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            raise Refusal(413, "Too large")
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            raise Refusal(400, "Not JSON")
        if not isinstance(body, dict):
            raise Refusal(400, "Not a JSON object")
        return session["person"], body


if __name__ == "__main__":
    LOADER = pinned_loader()
    print(f"An example host on {ORIGIN}, site {SITE}, agent {AGENT or '(none set)'}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Host).serve_forever()
