"""The headers of every call AI-UI makes through a model connection.

`connection_headers` builds them, for every endpoint and every kind of call. An admin adds
headers to a connection as `config["headers"]`, a list of `{"name", "value", "secret"}`; a
value is a fixed text, or holds `{conversation}`. `checked` guards what is saved and
`masked` what a browser sees.
"""

import hashlib
import hmac
import logging
import re
from urllib.parse import quote, urlsplit

from fastapi import HTTPException
from requests.structures import CaseInsensitiveDict

from sage_is_ai.env import (
    ENABLE_FORWARD_USER_INFO_HEADERS,
    SRC_LOG_LEVELS,
    WEBUI_SECRET_KEY,
)

log = logging.getLogger(__name__)
log.setLevel(SRC_LOG_LEVELS["MAIN"])

CONVERSATION = "{conversation}"
# AI-UI or its HTTP client sets these. A second one breaks the call or passes for someone else.
REFUSED = frozenset(
    ("authorization", "host", "content-length", "cookie", "content-type", "transfer-encoding")
)
NAME = re.compile(r"[A-Za-z0-9!#$%&'*+.^_`|~-]+")
VALUE = re.compile(r"[!-~]([ -~]*[!-~])?")


# ── Sending ──────────────────────────────────────────────────────────────────


def connection_headers(url, config=None, *, key=None, user=None, metadata=None):
    """Every header of one call but its content type. A header the admin set wins over an
    automatic one, in any letter case."""
    headers = CaseInsensitiveDict()
    talk = conversation(metadata)
    if key:
        headers["Authorization"] = f"Bearer {key}"
    if ENABLE_FORWARD_USER_INFO_HEADERS and user:
        headers["X-Sage-User-Name"] = quote(user.name, safe=" ")
        headers["X-Sage-User-Id"] = user.id
        headers["X-Sage-User-Email"] = user.email
        headers["X-Sage-User-Role"] = user.role
        if metadata and metadata.get("chat_id"):
            headers["X-Sage-Chat-Id"] = metadata["chat_id"]
    if _on(url, "openrouter.ai"):
        headers["HTTP-Referer"] = "https://sage.is/"
        headers["X-Title"] = "Sage.is AI"
    if talk and _on(url, "opencode.ai"):
        # OpenCode keeps one conversation on one backend by it, so its prompt cache stays warm.
        headers["x-opencode-session"] = talk
    for header in _listed(config):
        if wrong := fault(header):
            log.warning("A saved header is not sent. %s", wrong)
        elif CONVERSATION not in header["value"]:
            headers[header["name"]] = header["value"]
        elif talk:
            headers[header["name"]] = header["value"].replace(CONVERSATION, talk)
    return headers


def conversation(metadata):
    """One opaque value for each conversation, or None for a call that has none. A temporary
    chat has none either: they all share the id "local"."""
    if not isinstance(metadata, dict):
        return None
    chat, space, embed = (metadata.get(k) for k in ("chat_id", "space_id", "embed"))
    if chat and chat != "local":
        return _keyed(f"chat:{chat}")
    if isinstance(embed, dict) and embed.get("conversation"):
        return _keyed(f"embed:{embed.get('site')}:{embed['conversation']}")
    return _keyed(f"space:{space}") if space else None


def connection_config(configs, idx, url) -> dict:
    """One connection's settings, by its place in the list; by its URL in old settings."""
    return (configs or {}).get(str(idx), (configs or {}).get(url, {})) or {}


# ── Saving and showing ───────────────────────────────────────────────────────


def fault(header) -> str | None:
    """What is wrong with a header, in plain words that never repeat its value; or None."""
    header = header if isinstance(header, dict) else {}
    name, value = header.get("name"), header.get("value")
    if not isinstance(name, str) or not isinstance(value, str) or not name:
        return "A header needs a name and a value."
    if re.search(r"[\r\n]", name + value):
        return f"The header {name!r} has a line break in it. Put it on one line."
    if name.strip().lower() in REFUSED:
        return f'"{name}" can\'t be set here: AI-UI sets it itself.'
    if not NAME.fullmatch(name):
        return f"{name!r} can't be a header's name. Use letters, digits and hyphens."
    if not value:
        return f'The header "{name}" needs a value.'
    if not VALUE.fullmatch(value):
        return f'The value of "{name}" can hold only plain letters, digits, signs and spaces.'
    if re.search(r"\{\w*\}", value.replace(CONVERSATION, "")):
        return f'In the value of "{name}", only {CONVERSATION} can stand in braces.'
    return None


def masked(configs) -> dict:
    """The connections' settings as a browser may see them. In place of a secret value
    stands `kept`, a mark `checked` knows the value by when the form comes back."""

    def show(header):
        if not (isinstance(header, dict) and header.get("secret")):
            return header
        return {**header, "value": "", "kept": _mark(header.get("value"))}

    return {
        key: {**config, "headers": [show(h) for h in _listed(config)]} if _listed(config) else config
        for key, config in (configs or {}).items()
    }


def checked(configs, urls, stored, stored_urls) -> dict:
    """The connections' settings as they may be saved; a 400 says what is wrong. A secret
    that was not typed again keeps its stored value, for the same address only: a changed
    address must not carry it to another host."""
    secrets = {
        (_address(url), _mark(header.get("value"))): header.get("value")
        for idx, url in enumerate(stored_urls or [])
        for header in _listed(connection_config(stored, idx, url))
        if isinstance(header, dict) and header.get("secret")
    }

    def check(header, url):
        header = header if isinstance(header, dict) else {}
        name, value = (
            v.strip(" \t") if isinstance(v, str) else "" for v in (header.get("name"), header.get("value"))
        )
        secret, kept = bool(header.get("secret")), header.get("kept")
        if name and not value and kept:
            value = secrets.get((_address(url), kept), "") if secret else ""
            if not value:
                _refuse(f'Type the value of "{name}" again. A secret stays only with the address it was saved for.')
        clean = {"name": name, "value": value, "secret": secret}
        if wrong := fault(clean):
            _refuse(wrong)
        return clean

    def one(key, config):
        if not (isinstance(config, dict) and config.get("headers")):
            return config
        if not isinstance(config["headers"], list):
            _refuse("A connection's headers must be a list.")
        url = urls[int(key)] if key.isdigit() and int(key) < len(urls) else key
        headers = [check(header, url) for header in config["headers"]]
        names = [header["name"].lower() for header in headers]
        for header in headers:
            if names.count(header["name"].lower()) > 1:
                _refuse(f'The header "{header["name"]}" is there twice. Keep one.')
        return {**config, "headers": headers}

    return {key: one(key, config) for key, config in (configs or {}).items()}


def _refuse(message: str):
    raise HTTPException(status_code=400, detail=message)


def _listed(config) -> list:
    headers = config.get("headers") if isinstance(config, dict) else None
    return headers if isinstance(headers, list) else []


def _on(url, domain: str) -> bool:
    """Is the address on this domain? By its parsed host, never by what the text contains."""
    try:
        host = (urlsplit(url).hostname or "").rstrip(".")
    except ValueError:
        return False
    return host == domain or host.endswith(f".{domain}")


def _address(url) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return str(url)
    return f"{parts.scheme}://{parts.netloc}".lower()


def _mark(value) -> str:
    return _keyed(f"secret:{value}")


def _keyed(text: str) -> str:
    key = f"sage-connection-headers:{WEBUI_SECRET_KEY}"
    return hmac.new(key.encode(), text.encode(), hashlib.sha256).hexdigest()[:32]
