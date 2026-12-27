"""AI-UI's chat on another site: tickets, a turn, the frame and the loader
(docs/contracts/embed.md, version 1).

A site's server mints a ticket with its site secret. The frame holds the ticket
and asks for one model call at a time. A ticket is not an AI-UI login: only the
routes here read it, and `get_current_user` refuses it like any unknown token.

A turn runs as the site's own service account, through the same pipeline as
`/api/chat/completions`, so the agent's prompt, its knowledge and the privacy
filter apply unchanged. The request chooses nothing but its messages: the
agent, the tools, the token limit and the subject come from the ticket.

The paths sit at the root, outside the pages router, so the router is always
registered and answers its own 404 while ENABLE_EMBED is off (the SPA mount
would answer a 200 shell otherwise).
"""

import base64
import copy
import hashlib
import json
import logging
import re
import secrets
import threading
import time
import urllib.error
import urllib.request

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, Response
from fastapi.security import HTTPAuthorizationCredentials

from sage_is_ai.env import (
    EMBED_DOMAIN_PROOF,
    EMBED_FORMS_PER_HOUR,
    EMBED_SELF_SITE,
    EMBED_PROXY_HOPS,
    EMBED_PUBLIC_MODELS,
    EMBED_PUBLIC_TICKETS_PER_HOUR,
    EMBED_TURNS_PER_MINUTE,
    ENABLE_EMBED,
)
from sage_is_ai.models.embed import EmbedReceipts, EmbedTickets, EmbedTranscripts, TicketModel
from sage_is_ai.models.models import Models
from sage_is_ai.models.sites import SiteModel, Sites, public_refusal
from sage_is_ai.models.users import Users
from sage_is_ai.pages import ASSETS_DIR
from sage_is_ai.pages.shell import KIT_HREF, KIT_INTEGRITY, asset_url, brand_props
from sage_is_ai.pages.templates import render
from sage_is_ai.utils import embed
from sage_is_ai.utils.auth import bearer_security, get_verified_user
from sage_is_ai.utils.embed import Refused

log = logging.getLogger(__name__)
router = APIRouter()

DEFAULT_MAX_TOKENS = 1024
HARD_MAX_TOKENS = 4096

TURNS = embed.Window(EMBED_TURNS_PER_MINUTE, 60)
SITE_TURNS = embed.Window(EMBED_TURNS_PER_MINUTE * 30, 60)
PUBLIC_TICKETS = embed.Window(EMBED_PUBLIC_TICKETS_PER_HOUR, 3600)  # per network
SITE_PUBLIC_TICKETS = embed.Window(EMBED_PUBLIC_TICKETS_PER_HOUR * 50, 3600)  # per site
FORMS = embed.Window(EMBED_FORMS_PER_HOUR, 3600)  # per network
POW_AFTER = max(1, EMBED_PUBLIC_TICKETS_PER_HOUR // 3)  # public tickets a network gets in an hour before the work
SITE_FORMS = embed.Window(EMBED_FORMS_PER_HOUR * 20, 3600)  # per site
SINK_TIMEOUT = 8
DETAILS_FIRST = "details_first"  # the code of the 428 a turn answers until the visitor's form is in
# A provider refuses a model's malformed tool call with a 400. The same turn usually passes when asked again.
TURN_TRIES = 3
# What the box answers when a model or a sink could not. Never 502 or 504: a proxy in front of the box
# (Cloudflare) replaces the body of those two with its own page, and the frame loses the sentence.
COULD_NOT = 503


# ---- who is calling ----


def _enabled() -> None:
    """404, not 401: while off, the routes look never installed. Listed first
    in each handler so it fires before any auth answer."""
    if not ENABLE_EMBED:
        raise HTTPException(status_code=404)


def _bearer(auth: HTTPAuthorizationCredentials = Depends(bearer_security)) -> str:
    if auth is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    return auth.credentials


def _site(_on: None = Depends(_enabled), token: str = Depends(_bearer)) -> SiteModel:
    site = Sites.verify(token)
    if site is None:
        raise HTTPException(status_code=401, detail="That site secret is not known")
    return site


def _ticket(_on: None = Depends(_enabled), token: str = Depends(_bearer)) -> TicketModel:
    ticket = EmbedTickets.resolve(token)
    if ticket is None:
        raise HTTPException(status_code=401, detail="That ticket is not known or has ended")
    return ticket


def _refuse(error: Refused) -> HTTPException:
    return HTTPException(status_code=error.status, detail=error.detail)


def agent_for(site: SiteModel, agent_id: str):
    """The agent and its embed settings, when this site may use it; else None."""
    if not agent_id or agent_id not in (site.agents or []):
        return None
    agent = Models.get_model_by_id(agent_id)
    if agent is None or not agent.is_active:
        return None
    settings = agent.meta.model_dump().get("embed") or {}
    if not settings.get("enabled"):
        return None
    return agent, settings


def _live(ticket: TicketModel):
    """The ticket's site and agent, as they stand now: either may have been switched off since."""
    site = Sites.get(ticket.site_id)
    if site is None or not site.is_active:
        raise HTTPException(status_code=401, detail="That site is switched off")
    found = agent_for(site, ticket.agent_id)
    if found is None:
        raise HTTPException(status_code=403, detail="That agent is not offered on this site")
    return site, found[0], found[1]


def _client(request: Request) -> str:
    """The caller's network for the limits. Never the left end of X-Forwarded-For:
    a caller writes that. The entry EMBED_PROXY_HOPS from the right is the one
    our nearest proxy saw."""
    chain = [part.strip() for part in request.headers.get("x-forwarded-for", "").split(",") if part.strip()]
    if EMBED_PROXY_HOPS and chain:
        address = chain[-EMBED_PROXY_HOPS] if len(chain) >= EMBED_PROXY_HOPS else chain[0]
    else:
        address = request.client.host if request.client else ""
    return embed.bucket(address)


# ---- a site's day: alarms at half, four fifths and the whole of its cap ----

ALARMS = (50, 80, 100)
_alarmed: set = set()  # in this process's memory: the door that takes the alarm keeps one per site, level and day
_alarmed_lock = threading.Lock()


def _alarm(site: SiteModel, refused: bool = False) -> None:
    """Once a day as a site's spend passes each alarm: a log line and, when the site has
    a sink, one signed `site.alarm`. The Sites page shows it too.

    One event for each level the spend has truly crossed and that was not yet sent,
    with the true spend. `refused` says a turn was just refused for the cap: the chat is
    shut for the day, so level 100 is due even while the spend sits a little under the
    cap (a hold is refused before the spend itself gets there). Always a background
    task: a sink post never delays an answer.
    """
    if not site.daily_cap:
        return
    used = EmbedReceipts.spent(site.id)
    share = 100 * used // site.daily_cap
    day = time.strftime("%Y-%m-%d", time.gmtime())
    for level in ALARMS:
        key = (site.id, day, level)
        with _alarmed_lock:  # the check and the add are one step: this runs in threadpool threads
            due = (share >= level or (refused and level == 100)) and key not in _alarmed
            if due:
                _alarmed.add(key)
        if due:
            log.warning("embed site %s passed %s%% of its daily cap", site.id, level)
            if site.sink_url and site.sink_secret:
                # Signed and sent as every sink event is; a failed sink is logged there.
                # Whole numbers: the door that takes it refuses any other type.
                _send_to_sink(site.id, site.sink_url, site.sink_secret, embed.sink_event(
                    "site.alarm", site=site.id, level=int(level), used=int(round(used)), cap=int(round(site.daily_cap))))


# ---- tickets ----


def _mint(site: SiteModel, body: dict, *, actor: str, origin: str | None, public: bool) -> dict:
    found = agent_for(site, str(body.get("agent") or ""))
    if found is None:
        raise HTTPException(status_code=403, detail="That agent is not offered on this site")
    agent, settings = found
    if public and settings.get("kind") != "public":
        raise HTTPException(status_code=403, detail="That agent is not public")
    # Fails closed: a box that names no models for public chats mints no public ticket.
    if public and (agent.base_model_id or agent.id) not in EMBED_PUBLIC_MODELS:
        raise HTTPException(status_code=403, detail="That agent's model is not one public chats may use")
    asked = body.get("transcript") or settings.get("transcript") or "none"
    if asked not in embed.TRANSCRIPTS or asked not in (site.transcripts or []):
        if body.get("transcript"):
            raise HTTPException(status_code=403, detail=f"This site does not allow the {asked} transcript mode")
        asked = "none" if "none" in (site.transcripts or []) else site.transcripts[0]
    conversation = body.get("conversation")
    if conversation is not None and not (isinstance(conversation, str) and embed.CONVERSATION.match(conversation)):
        raise HTTPException(status_code=422, detail="conversation must be a short id")
    try:
        bound = {
            "origin": origin,
            "conversation": conversation,
            # A public ticket carries nothing a host's server did not vouch for.
            "subject": None if public else embed.guard_subject(body.get("subject")),
            "tools": [] if public else embed.guard_tools(body.get("tools")),
            "ui": [] if public else embed.guard_ui(body.get("ui")),
            "privacy": [] if public else embed.guard_privacy(body.get("privacy")),
        }
    except Refused as error:
        raise _refuse(error)
    token, ends = EmbedTickets.mint(
        site_id=site.id, agent_id=agent.id, actor=actor, transcript=asked,
        ttl=embed.guard_ttl(body.get("ttl")), **bound,
    )
    return {
        "ticket": token,
        "expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ends)),
        "transcript": asked,
        "capabilities": embed.CAPABILITIES,
    }


SELF_PAGE = re.compile(r"^page:/pages/[A-Za-z0-9/_.-]{0,160}$")


@router.post("/api/embed/v1/self/tickets")
async def mint_self_ticket(request: Request, body: dict, _on: None = Depends(_enabled),
                           user=Depends(get_verified_user)):
    """A ticket for the chat on AI-UI's own pages, for the person signed in here.

    The site is EMBED_SELF_SITE, its first agent answers, and the subject is
    the page's own path. The site's service account pays until each person
    pays as themselves (plan S12).
    """
    if not embed.same_origin(request.headers):
        raise HTTPException(status_code=403, detail="Only AI-UI's own pages mint this ticket")
    site = Sites.get(EMBED_SELF_SITE) if EMBED_SELF_SITE else None
    if site is None or not site.is_active or not site.agents:
        raise HTTPException(status_code=404, detail="AI-UI's own pages have no chat")
    marker = str(body.get("subject") or "")
    page = marker[len("page:"):] if SELF_PAGE.match(marker) else "/pages/"
    return _mint(site, {
        "agent": site.agents[0], "conversation": body.get("conversation"),
        "subject": {"ref": "page:" + page, "title": "AI-UI page " + page},
        "ui": ["navigate", "highlight"],
    }, actor=f"aiui:{user.id}", origin=(site.origins or [None])[0], public=False)


@router.post("/api/embed/v1/tickets")
async def mint_ticket(body: dict, site: SiteModel = Depends(_site)):
    actor = body.get("actor")
    if not isinstance(actor, str) or not embed.ACTOR.match(actor):
        raise HTTPException(status_code=422, detail="actor must be user:<name>, pass:<id> or visitor:<id>")
    origin = embed.origin(body.get("origin"))
    if origin is None or origin not in (site.origins or []):
        raise HTTPException(status_code=403, detail="That origin is not one of this site's")
    return _mint(site, body, actor=actor, origin=origin, public=False)


@router.post("/api/embed/v1/public/tickets")
async def mint_public_ticket(request: Request, body: dict, _on: None = Depends(_enabled)):
    # Only the frame's own page may ask: a script on another site cannot send this header.
    if not embed.same_origin(request.headers):
        raise HTTPException(status_code=403, detail="Only the chat's own page mints a public ticket")
    site = Sites.get(str(body.get("site") or ""))
    if site is None or not site.is_active:
        raise HTTPException(status_code=404, detail="No such site")
    refusal = public_refusal(site)
    if refusal:
        raise HTTPException(status_code=403, detail=refusal)
    network = _client(request)
    if PUBLIC_TICKETS.count(network) >= POW_AFTER and not embed.pow_ok(body.get("pow"), network):
        # A busy network proves it is worth the next chat: the frame hashes for about a second.
        raise HTTPException(status_code=428, detail={"challenge": embed.pow_challenge(network), "bits": embed.POW_BITS})
    if not PUBLIC_TICKETS.allow(network) or not SITE_PUBLIC_TICKETS.allow(site.id):
        raise HTTPException(status_code=429, detail="Too many chats started. Try again later.")
    visitor = "visitor:" + secrets.token_hex(8)
    return _mint(site, body, actor=visitor, origin=None, public=True)


# ---- what the frame shows ----


@router.get("/api/embed/v1/session")
async def session(ticket: TicketModel = Depends(_ticket)):
    site, agent, settings = _live(ticket)
    visitor = ticket.actor.startswith("visitor:")
    notice = ""
    if visitor:
        # A visitor meets the chat with no host to explain it: say who runs it and what answers.
        notice = (f"{site.name} runs this chat with Sage.is AI. Answers come from the "
                  f"{getattr(agent, 'base_model_id', None) or agent.id} model.")
        if not (embed.ask_mode(settings) == "up_front" and embed.forms_of(settings)):
            # Not above a form that asks for a name and email: there it reads as a contradiction.
            notice += " Please keep private details out of it."
    return {
        "agent": {"id": agent.id, "name": embed.display_name(settings, agent.name), "greeting": str(settings.get("greeting") or ""), "image": _picture(agent)},
        "notice": notice,
        "transcript": ticket.transcript,
        "ask_mode": embed.ask_mode(settings),
        "up_front_title": embed.up_front_title(settings),
        # A visitor's chat only: the frame then notes which page they are on, as the page reports it.
        "page_aware": embed.page_aware(settings) and visitor,
        # The sizes a visitor's turn is held to, so the frame keeps to them; none for anyone else.
        "max_turn_bytes": embed.MAX_VISITOR_TURN_BYTES if visitor else None,
        "max_message_bytes": embed.MAX_VISITOR_MESSAGE_BYTES if visitor else None,
        "forms": embed.forms_of(settings),
        "tools": [tool["name"] for tool in ticket.tools or []],
        "ui": ticket.ui or [],
        "subject": {key: (ticket.subject or {}).get(key, "") for key in ("ref", "title")},
    }


# ---- a turn ----


def max_tokens_for(settings: dict) -> int:
    try:
        return max(64, min(HARD_MAX_TOKENS, int(settings.get("max_tokens") or DEFAULT_MAX_TOKENS)))
    except (TypeError, ValueError):
        return DEFAULT_MAX_TOKENS


async def complete(request: Request, form: dict, payer, model: dict) -> dict:
    """One model call through the chat pipeline, as the site's service account."""
    from sage_is_ai.utils.chat import generate_chat_completion
    from sage_is_ai.utils.middleware import process_chat_payload

    metadata = form["metadata"]
    request.state.metadata = metadata
    form, metadata, _events = await process_chat_payload(request, form, payer, metadata, model)
    # The site's own list says which agents it may use; the service account needs no grant of its own.
    return await generate_chat_completion(request, form, user=payer, bypass_filter=True)


async def answer(request: Request, form: dict, payer, model: dict) -> dict:
    """The model's answer to one turn, asked again when the provider refuses a turn that carries tools.

    A model sometimes writes a tool call its provider rejects (a 400). That is not the person's
    doing, and the same turn usually passes on the next try, so it is asked up to TURN_TRIES
    times. Any other refusal, and a turn without tools, is raised at once.
    """
    for left in range(TURN_TRIES - 1, -1, -1):
        try:
            # A fresh copy each time: the chat pipeline writes into the form it is given.
            return await complete(request, copy.deepcopy(form), payer, model)
        except HTTPException as error:
            if error.status_code != 400 or not form.get("tools") or not left:
                raise
            log.warning("embed turn: the provider refused the model's answer (400); asking again, %s left", left)
    raise AssertionError("unreachable")  # the last try returns or raises


@router.post("/api/embed/v1/turn")
async def turn(request: Request, body: dict, background: BackgroundTasks, ticket: TicketModel = Depends(_ticket)):
    from sage_is_ai.privacy import hooks as privacy
    from sage_is_ai.utils.models import get_all_models

    site, agent, settings = _live(ticket)
    if not TURNS.allow(ticket.id) or not SITE_TURNS.allow(site.id):
        raise HTTPException(status_code=429, detail="Too many messages. Wait a moment.")
    visitor = ticket.actor.startswith("visitor:")
    try:
        clean = embed.guard_turn(body, visitor=visitor)
    except Refused as error:
        raise _refuse(error)
    if ticket.conversation and clean["conversation"] != ticket.conversation:
        raise HTTPException(status_code=403, detail="This ticket is for another conversation")
    if (visitor and embed.ask_mode(settings) == "up_front" and embed.forms_of(settings)
            and not EmbedTickets.has_form(site.id, ticket.conversation)):
        # Details first: no chat for a website visitor until this conversation's form reached the sink.
        raise HTTPException(status_code=428, detail={"code": DETAILS_FIRST, "message": "Send your details first. Then the chat starts."})

    payer = Users.get_user_by_id(site.user_id)
    if payer is None:
        raise HTTPException(status_code=500, detail="This site has no service account")
    if not getattr(request.app.state, "MODELS", None):
        await get_all_models(request, user=payer)
    model = request.app.state.MODELS.get(agent.id)
    if model is None:
        # An agent made since the list was last read.
        await get_all_models(request, user=payer)
        model = request.app.state.MODELS.get(agent.id)
    if model is None:
        raise HTTPException(status_code=503, detail="That agent's model is not available right now")
    if settings.get("require_filter", True) and not privacy.active_for(request, model):
        raise HTTPException(status_code=409, detail="This agent needs the privacy filter, and it is off for its model")

    limit = max_tokens_for(settings)
    receipt = EmbedReceipts.hold(
        site_id=site.id, agent_id=agent.id, actor=ticket.actor,
        conversation=clean["conversation"], amount=limit, cap=site.daily_cap,
    )
    if receipt is None:
        # Returned, not raised: a raised refusal drops its background tasks, and the alarm must not delay it.
        background.add_task(_alarm, site, True)
        return JSONResponse(status_code=402, content={"detail": "This site has reached its limit for today"})

    about = embed.subject_message(ticket.subject)
    # What the filter must replace: the values the host vouched for on the ticket,
    # and the ones its tool results named since.
    known = list(dict.fromkeys([*(ticket.privacy or []), *clean["private"]]))[: embed.MAX_PRIVACY_VALUES]
    offer = embed.forms_message(settings)
    if offer:
        # One system message: what the person looks at, then which forms the agent may show.
        about = {"role": "system", "content": ((about or {}).get("content", "") + "\n" + offer).strip()}
    # Details first: the visitor already gave them, so the agent has no form to offer.
    forms = embed.forms_of(settings) if offer and embed.ask_mode(settings) != "up_front" else None
    tools = embed.model_tools(ticket.tools or [], ticket.ui or [], forms)
    form = {
        "model": agent.id,
        # A copy: the filter writes its stand-ins into what the model gets, and a kept
        # chat must hold the person's own words.
        "messages": ([about] if about else []) + copy.deepcopy(clean["messages"]),
        "stream": False,
        "max_tokens": limit,
        **({"tools": tools, "tool_choice": clean.get("tool_choice", "auto")} if tools else {}),
        **({"temperature": clean["temperature"]} if "temperature" in clean else {}),
        "metadata": {
            "user_id": payer.id, "chat_id": None, "message_id": None, "session_id": None,
            "filter_ids": [], "tool_ids": None, "tool_servers": None, "files": None,
            "features": {}, "variables": {}, "model": model, "direct": False,
            "privacy": {"known": [{"kind": "name", "value": value} for value in known]},
            "embed": {"site": site.id, "actor": ticket.actor, "conversation": clean["conversation"]},
        },
    }
    # The stand-ins for this call live in memory: no real name goes into the shared table.
    request.state.privacy_memory = True
    try:
        response = await answer(request, form, payer, model)
        message = response["choices"][0]["message"]
    except HTTPException as error:
        EmbedReceipts.void(receipt)
        log.warning("embed turn refused upstream: %s", error.status_code)
        raise HTTPException(status_code=COULD_NOT, detail="The model could not answer. Try again.")
    except Exception as error:
        EmbedReceipts.void(receipt)
        # The kind of fault only: a provider's error text can carry the person's words.
        log.error("embed turn failed: %s", type(error).__name__)
        raise HTTPException(status_code=COULD_NOT, detail="The model could not answer. Try again.")

    usage = response.get("usage") or {}
    spent_in, spent_out = int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
    try:
        multiplier = float(settings.get("credit_multiplier") or 1)
    except (TypeError, ValueError):
        multiplier = 1.0
    credits = EmbedReceipts.settle(
        receipt, model=str(response.get("model") or agent.id),
        prompt_tokens=spent_in, completion_tokens=spent_out, multiplier=multiplier,
    )
    background.add_task(_alarm, site)  # after the answer is on its way: an alarm may post to the sink
    reply = {"role": "assistant", "content": message.get("content") or ""}
    if message.get("tool_calls"):
        reply["tool_calls"] = message["tool_calls"]
    # What the filter replaced in the frame's own messages. The answer comes back with the real
    # value, the next turn resends that answer as history, and by then the value must be listed.
    # Only words the frame sent: never a value from the agent's prompt or the host's subject card.
    own = "\n".join(m["content"] for m in clean["messages"] if isinstance(m.get("content"), str))
    replaced = (getattr(request.state, "privacy_table", None) or {}).values()
    caught = [real for real in dict.fromkeys(replaced) if real and real in own][: embed.MAX_PRIVACY_VALUES]
    if ticket.transcript == "aiui":
        kept = clean["messages"]
        if visitor:
            # A visitor's kept chat holds their own words, without the frame's notes to the model.
            kept = [{**m, "content": embed.visitor_words(m["content"])} if m["role"] == "user" else m for m in kept]
        try:
            EmbedTranscripts.keep(
                site_id=site.id, site_name=site.name, agent_id=agent.id, actor=ticket.actor,
                conversation=clean["conversation"], subject=ticket.subject,
                messages=kept + [reply], user_id=payer.id,
            )
        except Exception as error:
            # The answer still goes back; only its keeping failed. The kind of fault only.
            log.error("embed transcript not kept: %s", type(error).__name__)
    elif _keeps_at_sink(ticket, site) and not reply.get("tool_calls"):
        # A website with no server keeps its visitors' turns at its sink, after the answer is on its way.
        said = next((m.get("content") for m in reversed(clean["messages"]) if m.get("role") == "user"), "")
        event = embed.sink_event(
            "transcript.turn", site=site.id, agent=agent.id, actor=ticket.actor, conversation=clean["conversation"],
            turn={"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                  "user": embed.visitor_words(said), "assistant": reply["content"]},
        )
        background.add_task(_send_to_sink, site.id, site.sink_url, site.sink_secret, event)
    return {
        "message": reply,
        "finish_reason": response["choices"][0].get("finish_reason"),
        "usage": {"prompt_tokens": spent_in, "completion_tokens": spent_out, "credits": credits},
        "receipt": receipt,
        "private": caught,
    }


# ---- forms: the visitor's details go to the site's sink, never to a model ----


def _post_sink(url: str, secret: str, event: dict) -> int:
    if not embed.page_origin(url):
        return 0  # only http and https: Sites refuses any other address, and so does this
    raw = json.dumps(event, separators=(",", ":")).encode("utf-8")
    sent = urllib.request.Request(
        url, data=raw, method="POST",
        headers={"Content-Type": "application/json", "X-Sage-Signature": embed.sign(secret, raw),
                 "User-Agent": "Sage.is-AI-UI-embed/1"},
    )
    try:
        with urllib.request.urlopen(sent, timeout=SINK_TIMEOUT) as answer:  # nosec B310 — http(s) only, checked above
            return answer.status
    except urllib.error.HTTPError as error:
        return error.code
    except (urllib.error.URLError, TimeoutError, OSError):
        return 0


def _keeps_at_sink(ticket: TicketModel, site: SiteModel) -> bool:
    """A visitor's chat in the "host" mode, on a site whose host is its sink."""
    return ticket.transcript == "host" and ticket.actor.startswith("visitor:") and bool(site.sink_url and site.sink_secret)


def _send_to_sink(site_id: str, url: str, secret: str, event: dict) -> None:
    status = _post_sink(url, secret, event)
    if not 200 <= status < 300:
        log.warning("embed %s for site %s: the sink answered %s", event.get("type"), site_id, status)


@router.post("/api/embed/v1/forms/{name}")
async def submit_form(name: str, request: Request, body: dict, ticket: TicketModel = Depends(_ticket)):
    site, agent, settings = _live(ticket)
    definition = embed.forms_of(settings).get(name)
    if definition is None:
        raise HTTPException(status_code=404, detail="This chat has no such form")
    if not FORMS.allow(_client(request)) or not SITE_FORMS.allow(site.id):
        raise HTTPException(status_code=429, detail="Too many forms sent. Try again later.")
    chat = embed.guard_chat(body.get("chat") if isinstance(body, dict) else None)
    try:
        fields = embed.guard_submission(definition, body, chat)
    except Refused as error:
        raise _refuse(error)
    thanks = {"ok": True, "thanks": definition["thanks"]}
    # Counted from the conversation's first ticket: a visitor who comes back after a while
    # gets a fresh ticket, and their form must not read as a robot's.
    began = min(filter(None, [ticket.created_at, ticket.conversation and EmbedTickets.started(site.id, ticket.conversation)]),
                default=None)
    too_fast = began and time.time() - began < embed.MIN_FORM_SECONDS
    if str(body.get(embed.HONEYPOT) or "") or too_fast:
        # A robot: thanked like anyone, and nothing is sent.
        log.info("embed form dropped as automated on site %s", site.id)
        return thanks
    if not site.sink_url or not site.sink_secret:
        raise HTTPException(status_code=409, detail="This site has nowhere to send a form yet")
    page = str(body.get("page") or "")[:500]
    consent = definition["consent"]["text"]
    # How it was given: a ticked box, or words shown above "Start the chat".
    consent_by = body.get("consent_by") if body.get("consent_by") in embed.CONSENT_BY else "checkbox"
    event = embed.sink_event(
        "form.submitted",
        id=body.get("id"),
        site=site.id, agent=agent.id, form=name, actor=ticket.actor, conversation=ticket.conversation,
        page=page if embed.page_origin(page) in (site.origins or []) else "",
        ask_mode=embed.ask_mode(settings),
        fields=fields,
        consent={"text": consent, "sha256": hashlib.sha256(consent.encode("utf-8")).hexdigest(), "given": bool(consent),
                 "by": consent_by},
        chat=chat,
    )
    status = await run_in_threadpool(_post_sink, site.sink_url, site.sink_secret, event)
    if status == 0:
        # No answer at all (a timeout, a refused connection): once more, the same event. An answer is final.
        status = await run_in_threadpool(_post_sink, site.sink_url, site.sink_secret, event)
    if not 200 <= status < 300:
        log.warning("embed form sink for site %s answered %s", site.id, status)
        raise HTTPException(status_code=COULD_NOT, detail="Your details could not be sent. Try again.")
    if ticket.conversation:
        EmbedTickets.form_accepted(site.id, ticket.conversation)  # details first: this conversation may chat
    return thanks


# ---- the frame and the loader ----


# The box's own mark, as AI-UI's chat shows beside an agent with no picture.
MARK = "/static/icons/favicon.png"
PICTURE = re.compile(r"data:image/(png|jpeg|gif|webp);base64,[A-Za-z0-9+/=]+")


def _picture(agent) -> str:
    """The agent's picture when it travels inline (the frame loads nothing from
    elsewhere); any other address falls back to the box's mark."""
    url = str(getattr(getattr(agent, "meta", None), "profile_image_url", "") or "")
    return url if len(url) <= 300_000 and PICTURE.fullmatch(url) else MARK


@router.get("/embed/v1/chat", response_class=HTMLResponse)
async def frame(request: Request, site: str = "", agent: str = "", mode: str = "chat", theme: str = "",
                _on: None = Depends(_enabled)):
    found = Sites.get(site)
    if found is None or not found.is_active:
        raise HTTPException(status_code=404)
    config = {
        "site": found.id,
        "agent": agent if agent in (found.agents or []) else ((found.agents or [""])[0]),
        "mode": "form" if mode == "form" else "chat",
        "origins": found.origins or [],
    }
    page = render(
        "embed/chat.html",
        # `</` cannot end the data block early: JSON never needs a raw "<".
        config=json.dumps(config).replace("<", "\\u003c"),
        script=asset_url("embed/chat.js"),
        sheet=asset_url("embed/chat.css"),
        kit=KIT_HREF,
        kit_integrity=KIT_INTEGRITY,
        # The host page's light or dark, so the chat matches it; none means the visitor's own.
        theme=theme if theme in ("light", "dark") else "",
        brand=brand_props(request),
        mark=MARK,
    )
    return HTMLResponse(
        page,
        headers={
            # Only this site's own pages may frame the chat, and the page loads nothing from elsewhere.
            "Content-Security-Policy": embed.frame_ancestors(found.origins or []),
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
        },
    )


@router.get("/.well-known/sage-embed.txt")
async def domain_proof():
    """This box's proof that it holds its domain, for another box's Sites page.
    Not behind ENABLE_EMBED: a box with its own embed off may be a site of another box's chat."""
    if not EMBED_DOMAIN_PROOF:
        raise HTTPException(status_code=404)
    return PlainTextResponse(EMBED_DOMAIN_PROOF)


def loader_version() -> tuple[str, str]:
    """The loader's version (its SHA-384, cut short, for the name) and its SRI value."""
    raw = (ASSETS_DIR / "embed" / "loader.js").read_bytes()
    return embed.loader_name(raw), "sha384-" + base64.b64encode(hashlib.sha384(raw).digest()).decode()


@router.get("/embed/v1/loader-{version}.js")
async def loader_pinned(version: str, _on: None = Depends(_enabled)):
    """The loader under a name that changes with its bytes, for other people's sites:
    cached for good, and readable cross-origin so the page's integrity check can run.
    A snippet from an earlier release keeps the loader it names (embed/released/)."""
    raw = embed.loaders(ASSETS_DIR / "embed").get(version)
    if raw is None:
        raise HTTPException(status_code=404, detail="No loader by that version")
    return Response(
        raw,
        media_type="text/javascript",
        headers={"Cache-Control": "public, max-age=31536000, immutable", "Cross-Origin-Resource-Policy": "cross-origin",
                 "Access-Control-Allow-Origin": "*"},
    )


@router.get("/embed/v1/loader.js")
async def loader(_on: None = Depends(_enabled)):
    return FileResponse(
        ASSETS_DIR / "embed" / "loader.js",
        media_type="text/javascript",
        headers={"Cache-Control": "public, max-age=300", "Cross-Origin-Resource-Policy": "cross-origin"},
    )
