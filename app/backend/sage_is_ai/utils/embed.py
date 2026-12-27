"""The embed contract's rules that need no database (docs/contracts/embed.md, version 1).

Everything here is a plain function of its arguments: the shape of a secret and
a ticket, what a mint may carry, the four fields a turn may carry, how a host's
MCP tools become the model's tools, the limits, and the signature on a sink
event. The router (`routers/embed.py`) and the tables (`models/embed.py`) call
in; a test needs neither.
"""

import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import time
from html import escape
from pathlib import Path
from urllib.parse import urlsplit
from collections import defaultdict, deque
from urllib.parse import urlparse

CONTRACT = 1
CAPABILITIES = {
    "contract": CONTRACT,
    "blocks": ["card", "form"],
    "transports": ["relay"],
    "transcripts": ["host", "aiui", "none"],
    "ui": ["navigate", "highlight"],
}

SITE_PREFIX = "ss_"
KEY_PREFIX = "sp_"  # a program's key to the Sites API (routers/embed_sites.py)
TICKET_PREFIX = "st_"
TRANSCRIPTS = ("host", "aiui", "none")
ASK_MODES = ("up_front", "at_intent", "at_reward", "never")
KINDS = ("team", "client", "public")

MAX_TTL = 600
MAX_TOOLS = 32
MAX_TOOLS_BYTES = 64_000
MAX_TURN_BYTES = 256_000
MAX_VISITOR_TURN_BYTES = 16_000  # a website visitor's turn: the site pays for every byte
MAX_VISITOR_MESSAGE_BYTES = 4_000  # and, within it, the newest thing the visitor said
MAX_MESSAGES = 200
MAX_CARD = 1000
MAX_PRIVACY_VALUES = 200

TURN_FIELDS = ("messages", "tool_choice", "temperature", "conversation", "private")
MESSAGE_ROLES = ("user", "assistant", "tool")

SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
ACTOR = re.compile(r"^(user|pass|visitor):[A-Za-z0-9._@+-]{1,128}$")
CONVERSATION = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TOOL_NAME = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

# Tools the loader and the frame answer themselves. A host may not name one.
UI_TOOLS = {
    "navigate": {
        "name": "ui_navigate",
        "description": "Open a page of this site for the person. Give a path on this site, starting with /.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
    },
    "highlight": {
        "name": "ui_highlight",
        "description": "Point at one item on the page the person is looking at, by its reference.",
        "parameters": {"type": "object", "properties": {"ref": {"type": "string"}}, "required": ["ref"]},
    },
}
RESERVED_TOOLS = {"ui_navigate", "ui_highlight", "show_form"}


class Refused(Exception):
    """A request the contract refuses, with the status the router answers."""

    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


# ---- secrets and tickets ----


def digest(secret: str) -> str:
    """What is stored in place of a secret. The secret is random, so one SHA-256 is enough."""
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def new_token(prefix: str, ident: str) -> tuple[str, str]:
    """A fresh `<prefix><ident>.<secret>` and the digest to store. The token is shown once."""
    secret = secrets.token_urlsafe(32)
    return f"{prefix}{ident}.{secret}", digest(secret)


def split_token(prefix: str, token: str) -> tuple[str, str] | None:
    """`(ident, secret)` from a well-formed token of this kind, else None."""
    if not isinstance(token, str) or not token.startswith(prefix):
        return None
    ident, dot, secret = token[len(prefix) :].partition(".")
    if not dot or not ident or not secret:
        return None
    return ident, secret


def matches(secret: str, stored_digest: str) -> bool:
    return hmac.compare_digest(digest(secret), stored_digest or "")


def sign(secret: str, raw: bytes) -> str:
    """The `X-Sage-Signature` value for a sink event: HMAC-SHA256 over the raw body."""
    return "sha256=" + hmac.new(secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()


# ---- the loader's versions ----


def loader_name(raw: bytes) -> str:
    """A loader's version: its SHA-384, cut short, for the address."""
    return hashlib.sha384(raw).hexdigest()[:16]


def loaders(folder: Path) -> dict[str, bytes]:
    """Today's loader and every released one (kept in `released/`), by version.

    The version is counted from the bytes, never read from a file's name, so an
    address can only ever answer with the bytes its snippet's integrity value names.
    """
    files = [folder / "loader.js", *(folder / "released").glob("*.js")]
    return {loader_name(raw): raw for raw in (file.read_bytes() for file in files)}


# ---- origins and the frame ----


# A host and its port, and nothing that could mean more in the frame's policy: no `*`, space or `;`.
HOST = re.compile(r"([a-z0-9_.-]+|\[[0-9a-f:.]+\])(:[0-9]{1,5})?")


def origin(value: str) -> str | None:
    """`scheme://host[:port]` when `value` is exactly an origin, else None."""
    if not isinstance(value, str):
        return None
    parsed = urlparse(value.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        return None
    if parsed.path not in ("", "/") or parsed.params or parsed.query or parsed.fragment or "@" in parsed.netloc:
        return None
    if not HOST.fullmatch(parsed.netloc.lower()):
        return None
    return f"{parsed.scheme}://{parsed.netloc.lower()}"


def page_origin(url) -> str | None:
    """The origin a page's address is on, for checking it against a site's list."""
    if not isinstance(url, str):
        return None
    parsed = urlparse(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.netloc or "@" in parsed.netloc:
        return None
    return f"{parsed.scheme}://{parsed.netloc.lower()}"


def origins(values) -> list[str]:
    """The valid origins in `values`, in order, without repeats. A bad one is refused, not dropped."""
    kept = []
    for value in values or []:
        clean = origin(value)
        if clean is None:
            raise Refused(422, f"Not an origin: {value!r}. Write it as https://site.example")
        if clean not in kept:
            kept.append(clean)
    return kept


def same_origin(headers) -> bool:
    """A request from one of this box's own pages. The browser sets Sec-Fetch-Site
    itself; a script on another site cannot."""
    return headers.get("sec-fetch-site") == "same-origin"


def loader_tag(src: str, site_id: str, agent_id: str, attributes: dict | None = None) -> str:
    """The loader's script tag, every value escaped. `attributes` sit between the address and the site."""
    given = {"src": src, **(attributes or {}), "data-site": site_id, "data-agent": agent_id}
    return "<script " + " ".join(f'{name}="{escape(str(value), quote=True)}"' for name, value in given.items()) + " defer></script>"


def frame_ancestors(site_origins) -> str:
    """The frame page's `Content-Security-Policy`: only the site's own pages may frame it.

    Style attributes are allowed because startr.style's props live in them. The
    frame never parses outside markup (an answer goes in as text), and images,
    fonts and requests stay on this box, so a style can send nothing away.
    """
    return (
        "default-src 'self'; img-src 'self' data:; connect-src 'self'; style-src 'self'; "
        "style-src-attr 'unsafe-inline'; base-uri 'none'; form-action 'self'; "
        "frame-ancestors " + (" ".join(site_origins) if site_origins else "'none'")
    )


# ---- minting ----


def guard_subject(subject) -> dict | None:
    if not subject:
        return None
    if not isinstance(subject, dict):
        raise Refused(422, "subject must be an object")
    return {
        "ref": str(subject.get("ref") or "")[:128],
        "title": str(subject.get("title") or "")[:200],
        "card": str(subject.get("card") or "")[:MAX_CARD],
    }


def guard_tools(tools) -> list[dict]:
    """A host's tools, in MCP's tool shape, cut to what the contract carries."""
    if not tools:
        return []
    if not isinstance(tools, list) or len(tools) > MAX_TOOLS:
        raise Refused(413, f"A ticket carries at most {MAX_TOOLS} tools")
    kept, seen = [], set()
    for tool in tools:
        if not isinstance(tool, dict):
            raise Refused(422, "Each tool must be an object")
        name = tool.get("name")
        if not isinstance(name, str) or not TOOL_NAME.match(name):
            raise Refused(422, f"Not a tool name: {name!r}")
        if name in RESERVED_TOOLS or name in seen:
            raise Refused(422, f"The tool name {name!r} is taken")
        seen.add(name)
        schema = tool.get("inputSchema")
        if not isinstance(schema, dict):
            schema = {"type": "object", "properties": {}}
        annotations = tool.get("annotations") if isinstance(tool.get("annotations"), dict) else {}
        kept.append(
            {
                "name": name,
                "description": str(tool.get("description") or tool.get("title") or "")[:1024],
                "inputSchema": schema,
                "annotations": {"readOnlyHint": annotations.get("readOnlyHint") is True},
            }
        )
    if len(json.dumps(kept)) > MAX_TOOLS_BYTES:
        raise Refused(413, "The tools are too large for one ticket")
    return kept


def guard_ui(ui) -> list[str]:
    return [name for name in UI_TOOLS if isinstance(ui, list) and name in ui]


def guard_privacy(privacy) -> list[str]:
    values = privacy.get("values") if isinstance(privacy, dict) else None
    if not isinstance(values, list):
        return []
    return [str(value)[:200] for value in values if isinstance(value, str) and value.strip()][:MAX_PRIVACY_VALUES]


def guard_ttl(ttl) -> int:
    try:
        return max(30, min(MAX_TTL, int(ttl)))
    except (TypeError, ValueError):
        return MAX_TTL


def model_tools(tools: list[dict], ui: list[str], forms: dict | None = None) -> list[dict]:
    """What the model is offered: the host's tools, the loader's, and `show_form` when there is a form."""

    def function(name, description, parameters):
        return {"type": "function", "function": {"name": name, "description": description, "parameters": parameters}}

    offered = [function(tool["name"], tool["description"], tool["inputSchema"]) for tool in tools]
    offered += [function(**UI_TOOLS[name]) for name in ui if name in UI_TOOLS]
    if forms:
        offered.append(
            function(
                "show_form",
                "Show the person a form to fill in themselves. Never ask for these details in the chat.",
                {"type": "object", "properties": {"name": {"type": "string", "enum": sorted(forms)}}, "required": ["name"]},
            )
        )
    return offered


# ---- forms: the visitor's own details, never through a model ----

FIELD_TYPES = ("text", "email", "tel", "textarea", "checkbox")
FIELD_MAX = {"text": 200, "email": 254, "tel": 40, "textarea": 4000, "checkbox": 5}
EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,63}$")
TEL = re.compile(r"^[0-9+()./ -]{3,40}$")
SUBMISSION_ID = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
FORM_NAME = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
HONEYPOT = "website"
MIN_FORM_SECONDS = 2  # a person takes longer than this to read a form and fill it in
# The one form the agent page draws today. Others ride in meta.embed.forms as data.
CONTACT_FIELDS = (
    {"name": "name", "label": "Name", "type": "text"},
    {"name": "email", "label": "Email", "type": "email", "required": True},
    {"name": "phone", "label": "Phone", "type": "tel"},
    {"name": "message", "label": "What can we help with?", "type": "textarea"},
)
ASK_LINES = {
    "up_front": ("The visitor gave their name and email in the {forms} form before the chat began, and the team "
                 "will reply to them. Never ask for their details, and never point them to a form."),
    "at_intent": "Offer the {forms} form with show_form when the visitor wants a reply, a call, a quote or a visit.",
    "at_reward": "Offer the {forms} form with show_form after you have helped, when the visitor wants more.",
}


def form_definition(raw) -> dict | None:
    """A stored form, cut to what the frame draws. None for a shape that is not a form."""
    if not isinstance(raw, dict):
        return None
    fields = []
    for field in raw.get("fields") or []:
        if not isinstance(field, dict) or field.get("type") not in FIELD_TYPES:
            continue
        name = str(field.get("name") or "")
        if not FORM_NAME.match(name) or name == HONEYPOT:
            continue
        fields.append({
            "name": name, "label": str(field.get("label") or name)[:120], "type": field["type"],
            "required": bool(field.get("required")), "max": FIELD_MAX[field["type"]],
        })
    if not fields:
        return None
    consent = raw.get("consent") if isinstance(raw.get("consent"), dict) else {}
    return {
        "title": str(raw.get("title") or "Your details")[:120],
        "fields": fields,
        "consent": {"text": str(consent.get("text") or "")[:1000]},
        "privacy_url": str(raw.get("privacy_url") or "")[:500],
        "submit_label": str(raw.get("submit_label") or "Send")[:40],
        "thanks": str(raw.get("thanks") or "Thank you. We will be in touch.")[:500],
    }


def forms_of(settings: dict) -> dict:
    """An agent's forms, each cut to its drawable shape."""
    raw = settings.get("forms") if isinstance(settings.get("forms"), dict) else {}
    kept = {name: form_definition(form) for name, form in raw.items() if FORM_NAME.match(str(name))}
    return {name: form for name, form in kept.items() if form}


DISPLAY_NAME_MAX = 60


UP_FRONT_TITLE = "Before we chat"


def one_line(value, fallback: str) -> str:
    """A short label from the Embed page: one line, at most DISPLAY_NAME_MAX characters, else the fallback."""
    return " ".join(str(value or "").split())[:DISPLAY_NAME_MAX] or fallback


def display_name(settings: dict, fallback: str) -> str:
    """The name the chat shows: the embed page's own when set, else the Workshop name."""
    return one_line(settings.get("display_name"), fallback)


def up_front_title(settings: dict) -> str:
    """The heading of the form a website visitor fills in before the chat."""
    return one_line(settings.get("up_front_title"), UP_FRONT_TITLE)


def ask_mode(settings: dict) -> str:
    return settings.get("ask_mode") if settings.get("ask_mode") in ASK_MODES else "never"


def page_aware(settings: dict) -> bool:
    """Whether a visitor's chat is told which page it is on. On until an admin switches it off."""
    return settings.get("page_aware", True) is not False


CHAT_LINES = 40
CHAT_LINE_MAX = 2000


def guard_chat(raw) -> list[dict]:
    """The chat a form carries, as the visitor's browser sent it: the last 40 lines,
    each the visitor's or the agent's words. A chat stands in for a form's message."""
    if not isinstance(raw, list):
        return []
    kept = []
    for item in raw[-CHAT_LINES:]:
        if not isinstance(item, dict) or item.get("role") not in ("user", "assistant"):
            continue
        text = str(item.get("text") or "").strip()[:CHAT_LINE_MAX]
        if text:
            kept.append({"role": "visitor" if item["role"] == "user" else "agent", "text": text})
    return kept


def guard_submission(definition: dict, body, chat: list | None = None) -> dict:
    """The fields a form defines, checked. Every other key is dropped. In a chat, the
    visitor's own lines stand in for the message field the frame leaves out."""
    if not isinstance(body, dict):
        raise Refused(422, "A form is a JSON object")
    given = body.get("fields") if isinstance(body.get("fields"), dict) else {}
    said = any(line["role"] == "visitor" for line in chat or [])
    fields = {}
    for field in definition["fields"]:
        if field["name"] == "message" and said and not given.get("message"):
            fields["message"] = ""
            continue
        value = given.get(field["name"])
        if field["type"] == "checkbox":
            fields[field["name"]] = value is True
            if field["required"] and value is not True:
                raise Refused(422, f"{field['label']} is required")
            continue
        value = "" if value is None else str(value).strip()
        if field["required"] and not value:
            raise Refused(422, f"{field['label']} is required")
        if len(value) > field["max"]:
            raise Refused(422, f"{field['label']} is too long")
        if value and field["type"] == "email" and not EMAIL.match(value):
            raise Refused(422, f"{field['label']} is not an email address")
        if value and field["type"] == "tel" and not TEL.match(value):
            raise Refused(422, f"{field['label']} is not a phone number")
        fields[field["name"]] = value
    if definition["consent"]["text"] and body.get("consent") is not True:
        raise Refused(422, "Please tick the consent box")
    return fields


CONSENT_BY = ("checkbox", "notice")
# The note the frame puts ahead of a visitor's words for the model ("[The visitor sent the form.]\n").
FRAME_NOTE = re.compile(r"\A\[[^\]\n]{0,2000}\]\n")


def visitor_words(content) -> str:
    """What the visitor typed, without the frame's note to the model."""
    return FRAME_NOTE.sub("", content if isinstance(content, str) else "", count=1).strip()


def sink_event(kind: str, **body) -> dict:
    """One event for a site's sink: `id` and `at` let the sink drop a replay and judge age."""
    submission = body.pop("id", None)
    ident = submission if isinstance(submission, str) and SUBMISSION_ID.match(submission) else secrets.token_hex(16)
    return {"id": ident, "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "type": kind, **body}


def forms_message(settings: dict) -> str:
    """The line that tells the agent which forms it has and when to offer them."""
    forms, mode = forms_of(settings), ask_mode(settings)
    if not forms or mode == "never":
        return ""
    names = " or ".join(sorted(forms))
    return (ASK_LINES[mode].format(forms=names)
            + " Never ask for names, emails or phone numbers in the chat: the form collects them, and you never see them.")


def subject_message(subject: dict | None) -> dict | None:
    """The one system message that says what the person is looking at."""
    if not subject or not (subject.get("title") or subject.get("card")):
        return None
    lines = ["The person is looking at: " + (subject.get("title") or subject.get("ref") or "a page")]
    if subject.get("card"):
        lines.append(subject["card"])
    return {"role": "system", "content": "\n".join(lines)}


# ---- a turn ----


def _message(message) -> dict | None:
    if not isinstance(message, dict) or message.get("role") not in MESSAGE_ROLES:
        return None  # a system message from the frame, or a shape we do not know
    role = message["role"]
    content = message.get("content")
    clean = {"role": role, "content": content if isinstance(content, str) else ""}
    if role == "tool":
        if not isinstance(message.get("tool_call_id"), str):
            return None
        clean["tool_call_id"] = message["tool_call_id"][:128]
    if role == "assistant" and isinstance(message.get("tool_calls"), list):
        calls = []
        for call in message["tool_calls"]:
            function = call.get("function") if isinstance(call, dict) else None
            if not isinstance(function, dict) or not isinstance(function.get("name"), str):
                continue
            arguments = function.get("arguments")
            calls.append(
                {
                    "id": str(call.get("id") or "")[:128],
                    "type": "function",
                    "function": {"name": function["name"][:64], "arguments": arguments if isinstance(arguments, str) else "{}"},
                }
            )
        if calls:
            clean["tool_calls"] = calls
    return clean


def turn_bytes(value) -> int:
    """A size as the frame counts it too: compact JSON, in UTF-8."""
    return len(json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8", "surrogatepass"))


def guard_turn(body, visitor: bool = False) -> dict:
    """The five fields a turn may carry, cleaned. Every other field is dropped.
    A website visitor's turn is held to the smaller sizes."""
    if not isinstance(body, dict):
        raise Refused(422, "A turn is a JSON object")
    conversation = body.get("conversation")
    if not isinstance(conversation, str) or not CONVERSATION.match(conversation):
        raise Refused(422, "conversation must be a short id")
    raw = body.get("messages")
    if not isinstance(raw, list) or not raw:
        raise Refused(422, "messages must be a list with something in it")
    if len(raw) > MAX_MESSAGES:
        raise Refused(413, "This conversation is too long. Start a new one.")
    messages = [clean for clean in map(_message, raw) if clean is not None]
    if not messages or messages[-1]["role"] not in ("user", "tool"):
        raise Refused(422, "The last message must come from the person or a tool")
    turn = {"messages": messages, "conversation": conversation}
    if body.get("tool_choice") in ("auto", "none"):
        turn["tool_choice"] = body["tool_choice"]
    temperature = body.get("temperature")
    if isinstance(temperature, (int, float)) and not isinstance(temperature, bool) and 0 <= temperature <= 2:
        turn["temperature"] = temperature
    # Values a tool result named as private. A frame can only add to what is replaced.
    turn["private"] = guard_privacy({"values": body.get("private")})
    if visitor:
        # Both counted as the frame counts them: it leaves out the oldest exchanges until the turn
        # fits, so only a newest message that is too long by itself is refused.
        said = next((message["content"] for message in reversed(messages) if message["role"] == "user"), "")
        if len(said.encode("utf-8", "surrogatepass")) > MAX_VISITOR_MESSAGE_BYTES or turn_bytes(turn) > MAX_VISITOR_TURN_BYTES:
            raise Refused(413, "That message is too long")
    elif len(json.dumps(turn)) > MAX_TURN_BYTES:
        raise Refused(413, "That message is too long")
    return turn


# ---- limits ----


LOCAL_HOSTS = ("localhost", "127.0.0.1", "[::1]")


def local_origin(origin: str) -> bool:
    """A development origin: localhost, a loopback address, or a .localhost or .test name."""
    host = urlsplit(str(origin or "")).hostname or ""
    host = f"[{host}]" if ":" in host else host
    return host in LOCAL_HOSTS or host.endswith((".localhost", ".test"))


def bucket(address: str) -> str:
    """Who an address counts as: an IPv4 /24 or an IPv6 /64, so one network is one caller."""
    try:
        ip = ipaddress.ip_address((address or "").strip())
    except ValueError:
        return "unknown"
    prefix = 24 if ip.version == 4 else 64
    return str(ipaddress.ip_network(f"{ip}/{prefix}", strict=False))


class Window:
    """At most `limit` events per `seconds` for each key, in this process's memory."""

    def __init__(self, limit: int, seconds: int):
        self.limit = limit
        self.seconds = seconds
        self._seen: dict[str, deque] = defaultdict(deque)

    def allow(self, key: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        seen = self._seen[key]
        while seen and seen[0] <= now - self.seconds:
            seen.popleft()
        if len(seen) >= self.limit:
            return False
        seen.append(now)
        return True

    def count(self, key: str, now: float | None = None) -> int:
        """How many events this key has in the window now."""
        now = time.monotonic() if now is None else now
        return sum(1 for at in self._seen.get(key, ()) if at > now - self.seconds)


# ---- proof of work: a busy network's next public chat costs it a second of hashing ----

POW_BITS = 16
POW_SECONDS = 120
_spent_work: dict[str, float] = {}


def _work_key() -> bytes:
    from sage_is_ai.env import WEBUI_SECRET_KEY

    return ("sage-embed-pow:" + str(WEBUI_SECRET_KEY)).encode("utf-8")


def pow_challenge(network: str, now: float | None = None) -> str:
    """A challenge bound to one network, good for two minutes, kept nowhere."""
    ends = int((now or time.time()) + POW_SECONDS)
    sign = hmac.new(_work_key(), f"{network}.{ends}".encode(), hashlib.sha256).hexdigest()[:32]
    return f"{ends}.{sign}"


def zero_bits(digest: bytes) -> int:
    bits = 0
    for byte in digest:
        if byte == 0:
            bits += 8
            continue
        return bits + 8 - byte.bit_length()
    return bits


def pow_ok(work, network: str, now: float | None = None) -> bool:
    """A solved challenge for this network, not yet used and not yet ended."""
    now = now or time.time()
    if not isinstance(work, dict):
        return False
    challenge, nonce = str(work.get("challenge") or ""), str(work.get("nonce") or "")[:32]
    ends, _, sign = challenge.partition(".")
    if not ends.isdigit() or int(ends) < now or not nonce:
        return False
    if not hmac.compare_digest(sign, pow_challenge(network, int(ends) - POW_SECONDS).partition(".")[2]):
        return False
    if zero_bits(hashlib.sha256(f"{challenge}:{nonce}".encode()).digest()) < POW_BITS:
        return False
    for used, until in list(_spent_work.items()):
        if until < now:
            _spent_work.pop(used, None)
    if challenge in _spent_work:
        return False
    _spent_work[challenge] = int(ends)
    return True
