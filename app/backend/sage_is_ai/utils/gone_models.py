"""Agents whose model is gone: seeing it, and moving them to the one model an admin named.

An agent names a base model. When its provider retires that model the agent stops
answering, and nothing says so. A look, once an hour, asks every connection for its
list with the box's own access and keeps what it saw (`AGENT_MODEL_WATCH`).

Two rules, one function each, and the timer, the admin's button and the Agents page
all use them:

- `judge` says what became of a model. "gone" is proof, never the lack of an answer:
  the connection whose own list once had the model has answered again and again, over
  24 hours of looks, with a list that has other models and not this one.
- `why_it_stays` says whether an agent may move, and if not, why.

A move changes the base model and `reasoning_effort`, and leaves both old values on the
agent under `meta.model_moved`. Nothing moves back by itself, and nothing moves twice.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, Iterable, Literal, Optional

from fastapi import Request
from pydantic import BaseModel, ValidationError

from sage_is_ai import env
from sage_is_ai.config import AGENT_MODEL_WATCH, AGENT_REPLACEMENT
from sage_is_ai.models.functions import Functions
from sage_is_ai.models.models import ModelModel, Models
from sage_is_ai.models.users import Users
from sage_is_ai.privacy import hooks as privacy
from sage_is_ai.routers import ollama, openai
from sage_is_ai.utils.models import get_all_models
from sage_is_ai.utils.try_sage_hidden_connections import (
    filter_models_to_allowlist,
    get_hidden_connections,
)

log = logging.getLogger(__name__)

INTERVAL = 60 * 60
# Two looks further apart than this had the box asleep or busy between them: the time
# between them was not watched, so it does not count.
LONGEST_GAP = INTERVAL * 5 // 4
GONE_AFTER = 24 * 60 * 60
START_AFTER = 60  # the first look waits until the box is up

NOTE = "model_moved"  # the key in an agent's `meta`

# What "" means is the provider's own default.
Effort = Literal["", "none", "minimal", "low", "medium", "high", "xhigh"]

# here      a connection offers it
# silent    its connection does not answer: nobody can tell
# off       an admin switched its connection off, changed or removed it, or took the
#           model off its list
# unsure    no look ever saw a connection that had it, and one that is switched off or
#           does not answer may
# unknown   the same, and every connection answers without it
# missing   its own connection answers without it, for less than 24 hours of looks
# gone      the same, for 24 hours of looks
State = Literal["here", "silent", "off", "unsure", "unknown", "missing", "gone"]
LOST = ("off", "unsure", "unknown", "missing", "gone")


# ── What an agent remembers ──────────────────────────────────────────────────


class Held(BaseModel):
    model: str
    effort: Any = None  # None: the agent had no `reasoning_effort` of its own


class Past(BaseModel):
    """An agent's one move: what it had, what it was given, and whether an admin
    took it back."""

    at: int
    was: Held
    now: Held
    undone: bool = False


def past(agent: ModelModel) -> Optional[Past]:
    """The agent's move, while it still describes the agent. Once a person picks
    another base model it is history, and says nothing about the new one."""
    try:
        note = Past.model_validate(getattr(agent.meta, NOTE, None))
    except ValidationError:
        return None
    held = note.was if note.undone else note.now
    return note if held.model == agent.base_model_id else None


def _params(agent: ModelModel, effort) -> dict:
    params = agent.params.model_dump()
    params.pop("reasoning_effort", None)
    return params if effort in (None, "") else {**params, "reasoning_effort": effort}


def _effort(agent: ModelModel):
    return agent.params.model_dump().get("reasoning_effort")


# ── Looking ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True, eq=False)
class Connection:
    id: str
    on: bool
    # What the model list says about each of its models: whose it is, and which one.
    # The privacy filter tells connections apart by it.
    entry: dict
    listed: dict  # its own answer, by the name agents use; empty when it gave none
    offered: frozenset  # what this box offers from it

    def has(self, name: str, among: Iterable[str]) -> bool:
        """Ollama's names may leave off the tag, as in get_all_models."""
        return name in among or (
            self.entry["owned_by"] == "ollama"
            and any(each.split(":")[0] == name for each in among)
        )


def _listed(reply, prefix: str) -> dict:
    """The models in a provider's answer. A refusal, an error, an outage and an empty
    list all come out empty: none of them says anything about a model."""
    if isinstance(reply, dict):
        reply = None if reply.get("error") else reply.get("data") or reply.get("models")
    models = {}
    for model in reply if isinstance(reply, list) else []:
        name = isinstance(model, dict) and (
            model.get("id") or model.get("model") or model.get("name")
        )
        if name:
            models[f"{prefix}.{name}" if prefix else name] = model
    return models


async def _ask(router, url: str, path: str, key, settings: dict, entry: dict) -> Connection:
    on = bool(settings.get("enable", True))
    prefix = settings.get("prefix_id") or ""
    chosen = {f"{prefix}.{m}" if prefix else m for m in settings.get("model_ids") or []}
    # Azure lists what it sells, not what was deployed here.
    asks = on and not settings.get("azure")
    listed = _listed(await router.send_get_request(f"{url}{path}", key) if asks else None, prefix)
    offered = set(listed)
    if entry.get("_try_sage_hidden_id"):
        marked = [{"id": name, **entry} for name in listed]
        offered = {m["id"] for m in filter_models_to_allowlist(marked, entry["_try_sage_hidden_id"])}
    elif chosen:
        # An OpenAI-style connection offers the chosen names whatever its provider lists.
        offered = chosen if router is openai else offered & chosen
    # Another key or another prefix is another connection: what it lacks was never its.
    ident = json.dumps([entry["owned_by"], url, key, prefix])
    return Connection(
        id=hashlib.sha256(ident.encode()).hexdigest()[:16],
        on=on,
        entry={"connection_type": settings.get("connection_type") or entry["connection_type"],
               **{k: v for k, v in entry.items() if k != "connection_type"}},
        listed=listed,
        offered=frozenset(offered if on else ()),
    )


async def look(request: Request) -> list[Connection]:
    """Ask every connection for its models, with the box's own keys and nobody's name:
    a person's own connections decide nothing here.

    An API that is switched off as a whole has no connections here. Every box carries
    a default address for one it may never have used."""
    config = request.app.state.config

    def settings(configs, idx, url):
        return configs.get(str(idx), configs.get(url, {})) or {}  # by URL: legacy

    asks = []
    keys = config.OPENAI_API_KEYS
    for idx, url in enumerate(config.OPENAI_API_BASE_URLS if config.ENABLE_OPENAI_API else ()):
        entry = {"owned_by": "openai", "urlIdx": idx, "connection_type": "external"}
        own = settings(config.OPENAI_API_CONFIGS, idx, url)
        key = keys[idx] if idx < len(keys) else ""
        asks.append(_ask(openai, url, "/models", key, own, entry))
    for idx, url in enumerate(config.OLLAMA_BASE_URLS if config.ENABLE_OLLAMA_API else ()):
        entry = {"owned_by": "ollama", "ollama": {"urls": [idx]}, "connection_type": "local"}
        own = settings(config.OLLAMA_API_CONFIGS, idx, url)
        asks.append(_ask(ollama, url, "/api/tags", own.get("key"), own, entry))
    for hidden in get_hidden_connections(request.app):
        entry = {"owned_by": "openai", "urlIdx": -1, "connection_type": "external",
                 "_try_sage_hidden_id": hidden["id"]}
        asks.append(_ask(openai, hidden["url"], "/models", hidden.get("key"), {}, entry))
    return list(await asyncio.gather(*asks))


def choices(connections: list[Connection]) -> list[str]:
    """The models a replacement is picked from: what a connection offers now, less
    the ones an admin switched off."""
    off = {m.id for m in Models.get_base_models() if not m.is_active}
    return sorted({name for c in connections for name in c.offered} - off, key=str.lower)


# ── What became of a model ───────────────────────────────────────────────────


def judge(name: str, known: dict, connections: list[Connection], now: int, counts: bool) -> dict:
    """What this look says about one model, on top of what is `known`. The only place
    that decides a model is gone.

    `counts` is False on a process's first look: the time before it was not watched."""
    listing = [c for c in connections if c.on and c.has(name, c.listed)]
    home = next((c for c in connections if c.id == known.get("home")), None)
    # Its own connection answered with other models. Whatever this box goes on
    # offering from that connection, the model is not there.
    left = home is not None and home.on and bool(home.listed) and home not in listing
    serving = [
        c for c in connections
        if c.on and c.has(name, c.offered) and not (left and c is home)
    ]  # fmt: skip
    if serving:
        if home not in listing:
            home = next((c for c in serving if c in listing), home)
        return {
            "state": "here",
            "home": home.id if home else known.get("home", ""),
            "served": [c.entry for c in serving],
            "can": _can(name, serving),
        }

    seen = {**known, "last": 0, "served": [home.entry] if home else []}
    if left:
        gap = now - known.get("last", 0)
        watched = gap if counts and 0 < gap <= LONGEST_GAP else 0
        counted = known.get("counted", 0) + watched
        state: State = "gone" if counted >= GONE_AFTER else "missing"
        return {**seen, "state": state, "first": known.get("first") or now, "last": now, "counted": counted}
    if known.get("home"):
        state = "silent" if home and home.on and not home.listed else "off"
    elif not any(c.offered for c in connections):
        state = "silent"
    else:
        state = "unknown" if all(c.offered for c in connections) else "unsure"
    return {**seen, "state": state}


def _can(name: str, serving: list[Connection]) -> dict:
    """What the app knows a model can do, and nothing it would have to guess: the
    admin's own "no", or a provider's list that says it."""
    said = next((c.listed[name] for c in serving if name in c.listed), {})
    can = {}
    takes = (said.get("architecture") or {}).get("input_modalities")
    if isinstance(takes, list):
        can["vision"] = "image" in takes
    supports = said.get("supported_parameters")
    if isinstance(supports, list):
        can["tools"] = "tools" in supports
    row = Models.get_model_by_id(name)
    if row and not row.base_model_id and (row.meta.capabilities or {}).get("vision") is False:
        can["vision"] = False
    return can


@dataclass(frozen=True)
class Watch:
    """What the last look left, and the replacement as it is named now."""

    models: dict
    replacement: dict
    # This look came on time after the one before it. A box that just woke or just
    # started looks first, and moves nothing until the next one.
    steady: bool = False

    @property
    def to(self) -> str:
        return self.replacement.get("model") or ""

    def state(self, name: str) -> State:
        return self.models.get(name, {}).get("state", "here")


def last_look() -> Watch:
    """For the page: no provider is asked."""
    return Watch(AGENT_MODEL_WATCH.fresh().get("models", {}), AGENT_REPLACEMENT.fresh())


async def check(request: Request, connections: Optional[list[Connection]] = None) -> Watch:
    """Look, and keep what was seen."""
    if connections is None:
        connections = await look(request)
    # From here on nothing is awaited.
    state = request.app.state
    first, state.gone_models_looked = not getattr(state, "gone_models_looked", False), True
    replacement, now, steady = AGENT_REPLACEMENT.fresh(), int(time.time()), False
    names = _names(request, replacement.get("model"))

    def keep(saved: dict) -> dict:
        nonlocal steady
        steady = not first and 0 <= now - saved.get("looked", 0) <= LONGEST_GAP
        known = saved.get("models", {})
        models = {n: judge(n, known.get(n, {}), connections, now, not first) for n in sorted(names)}
        return {"looked": now, "models": models}

    return Watch(AGENT_MODEL_WATCH.change(keep)["models"], replacement, steady)


def agents() -> list[ModelModel]:
    return [m for m in Models.get_all_models() if m.base_model_id]


def _names(request: Request, replacement: Optional[str]) -> set[str]:
    """The models worth watching: every agent's, the ones moved agents came from, and
    the replacement. An agent built on another agent, on a pipe or on an arena names
    nothing a provider could retire."""
    everyone = agents()
    names = {a.base_model_id for a in everyone} | {replacement or ""}
    names |= {note.was.model for note in map(past, everyone) if note}
    names -= {a.id for a in everyone} | {""}
    pipes = {f.id for f in Functions.get_functions_by_type("pipe")}
    served = getattr(request.app.state, "MODELS", None) or {}
    return {
        n for n in names
        if n.split(".")[0] not in pipes and not (served.get(n) or {}).get("arena")
    }  # fmt: skip


# ── Whether an agent may move ────────────────────────────────────────────────


def state_of(agent: ModelModel, watch: Watch) -> State:
    """What became of this agent's model. One nobody ever saw may live on its owner's
    own connection, which only their browser knows: then nobody can tell."""
    state = watch.state(agent.base_model_id)
    if state == "unknown":
        owner = Users.get_user_by_id(agent.user_id)
        ui = (owner and owner.settings and owner.settings.ui) or {}
        if (ui.get("directConnections") or {}).get("OPENAI_API_BASE_URLS"):
            return "silent"
    return state


def is_lost(agent: ModelModel, watch: Watch) -> bool:
    return state_of(agent, watch) in LOST


def needs(agent: ModelModel, watch: Watch) -> set[str]:
    """What this agent uses that not every model has, less what its old model is known
    to have lacked. Its tools work with any model unless it hands them over natively."""
    meta = agent.meta.model_dump()
    uses = set()
    if (meta.get("capabilities") or {}).get("vision"):
        uses.add("vision")
    if meta.get("toolIds") and agent.params.model_dump().get("function_calling") == "native":
        uses.add("tools")
    could = watch.models.get(agent.base_model_id, {}).get("can", {})
    return {ability for ability in uses if could.get(ability) is not False}


def _loses_the_filter(request: Request, agent: ModelModel, watch: Watch) -> bool:
    """Whether the privacy filter was on for this agent and would be off after. What
    cannot be told counts as on."""
    if (privacy.config(request).get("models") or {}).get(agent.id) is not None:
        return False  # its own rule, which goes where it goes

    def filtered(name):
        served = watch.models.get(name, {}).get("served") or []
        return [privacy.active_for(request, {**entry, "id": name}) for entry in served]

    # No connection known: the filter's own answer for an agent whose base is missing.
    stub = {"id": agent.id, "info": {"base_model_id": agent.base_model_id}}
    before = filtered(agent.base_model_id) or [privacy.active_for(request, stub)]
    after = filtered(watch.to)
    return any(before) and not (after and all(after))


def why_it_stays(request: Request, agent: ModelModel, watch: Watch, by_admin: bool = False) -> str:
    """Why this agent may not move, or nothing when it may. The only place that
    decides it. The timer asks as it is; an admin's own button does not wait for the 24
    hours, and may move an agent whose connection no look ever saw."""
    state = state_of(agent, watch)
    if state == "here":
        return "Its model is offered."
    if state == "silent":
        return "A connection does not answer now, so nobody can tell."
    if state == "off":
        return "Its connection was switched off, changed or removed, or its list was shortened."
    if state == "unsure":
        return "A connection is switched off or does not answer, and the model may be there. Remove that connection if nobody uses it."
    if not watch.to:
        return "No replacement is named."
    row = Models.get_model_by_id(watch.to)
    switched_off = row and not row.base_model_id and not row.is_active
    if switched_off or watch.models.get(watch.to, {}).get("state") != "here":
        return "The replacement itself is not offered now."
    note = past(agent)
    if note and not note.undone:
        return "It has moved once already."
    if not by_admin:
        if note:
            return "An admin undid its move."
        if state == "missing":
            return "It moves by itself after 24 hours of checks without its model."
        if state == "unknown":
            return "No check ever saw which connection had its model, so only an admin can move it."

    site = agent.meta.model_dump().get("embed") or {}
    if site.get("enabled") and site.get("kind") == "public" and watch.to not in env.EMBED_PUBLIC_MODELS:
        return "It is public on a website, and the replacement is not allowed for public chats."
    if _loses_the_filter(request, agent, watch):
        return "The privacy filter would be off after the move, and it was on before or nobody can tell."
    can = watch.models[watch.to].get("can", {})
    lacks = {ability for ability in needs(agent, watch) if can.get(ability) is False}
    if "vision" in lacks:
        return "It takes pictures, and the replacement cannot."
    if "tools" in lacks:
        return "It hands its tools to the model, and the replacement cannot take them."
    return ""


# ── Moving, and putting back ─────────────────────────────────────────────────


@dataclass(frozen=True)
class Plan:
    move: list[str]
    stay: Counter  # reason -> how many
    not_known: Counter  # an ability nobody knows about -> how many of `move` use it
    unseen: int  # how many of `move` had a model no look ever saw


def plan(request: Request, watch: Watch, by_admin: bool = False) -> Plan:
    move, stay, not_known, unseen = [], Counter(), Counter(), 0
    can = watch.models.get(watch.to, {}).get("can", {})
    for agent in agents():
        if not is_lost(agent, watch):
            continue
        why = why_it_stays(request, agent, watch, by_admin)
        if why:
            stay[why] += 1
            continue
        move.append(agent.id)
        unseen += state_of(agent, watch) == "unknown"
        not_known.update(a for a in needs(agent, watch) if can.get(a) is None)
    return Plan(move, stay, not_known, unseen)


async def move_agents(request: Request, watch: Watch, by_admin: bool = False) -> dict[str, int]:
    """Move every agent that may, and answer with each one's id and its time. Each is
    asked about again as it is stored at that moment."""
    effort, at, moved = watch.replacement.get("reasoning_effort") or None, int(time.time()), {}

    def change(agent: ModelModel) -> Optional[dict]:
        if why_it_stays(request, agent, watch, by_admin):
            return None
        note = Past(
            at=at,
            was=Held(model=agent.base_model_id, effort=_effort(agent)),
            now=Held(model=watch.to, effort=effort),
        )
        return {
            "base_model_id": watch.to,
            "params": _params(agent, effort),
            "meta": {**agent.meta.model_dump(), NOTE: note.model_dump()},
        }

    for id in plan(request, watch, by_admin).move:
        if Models.change_base_model(id, change):
            moved[id] = at
        await asyncio.sleep(0)  # let the box answer somebody
    if moved:
        log.info("%s agents moved to %s: their model is gone", len(moved), watch.to)
        await reindex(request, {watch.to})
    return moved


async def put_back(
    request: Request, back: dict[str, Optional[int]], watch: Optional[Watch] = None
) -> list[str]:
    """Give agents their old model again. With a `watch` it is Put back: only a model
    that is offered now, and the agent forgets the move. Without one it is Undo: the
    old model may still be gone, so the agent keeps a note that the timer leaves alone.

    A time beside an id names the move meant; None is whichever it holds."""

    def change(agent: ModelModel) -> Optional[dict]:
        note = past(agent)
        if not note or note.undone or back[agent.id] not in (None, note.at):
            return None
        if watch and watch.state(note.was.model) != "here":
            return None
        # A thinking level somebody chose since is theirs.
        kept = (_effort(agent) or None) != (note.now.effort or None)
        meta = agent.meta.model_dump()
        del meta[NOTE]
        if not watch:
            meta[NOTE] = {**note.model_dump(), "undone": True}
        return {
            "base_model_id": note.was.model,
            "params": _params(agent, _effort(agent) if kept else note.was.effort),
            "meta": meta,
        }

    done = [saved for saved in (Models.change_base_model(id, change) for id in back) if saved]
    if done:
        await reindex(request, {agent.base_model_id for agent in done} if watch else set())
    return [agent.id for agent in done]


async def reindex(request: Request, names: set[str]) -> None:
    """Rebuild the chat's model index, and ask the providers again when a name in use
    is not in the cached list yet."""
    cached = {m["id"] for m in getattr(request.app.state, "BASE_MODELS", None) or []}
    try:
        await get_all_models(request, refresh=not names <= cached)
    except Exception as e:  # the write landed; a stale index must not fail it
        log.warning("model index refresh failed after a move: %s: %s", type(e).__name__, e)


# ── The timer ────────────────────────────────────────────────────────────────


def _due() -> int:
    """Seconds until the next look, counted from the last one by any worker."""
    ago = int(time.time()) - AGENT_MODEL_WATCH.fresh().get("looked", 0)
    return INTERVAL - ago if 0 <= ago < INTERVAL else 0


async def tick(request: Request) -> None:
    if _due() > START_AFTER:
        # Another worker looked, and may have moved agents this one still lists.
        await reindex(request, set())
        return
    watch = await check(request)
    if watch.steady:
        await move_agents(request, watch)


async def keep_watch(request: Request) -> None:
    """Runs as long as the box does. With several workers each has one; the saved time
    of the last look keeps them to one look an hour, and a second look or a second move
    at the same moment changes nothing."""
    pause = START_AFTER
    while True:
        await asyncio.sleep(pause)
        pause = START_AFTER
        try:
            await tick(request)
            pause = max(START_AFTER, _due())
        except Exception:
            log.exception("looking for agents whose model is gone failed; it is tried again")
