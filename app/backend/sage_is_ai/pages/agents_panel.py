"""The Agents surface, server-rendered. The first migration driven by a number.

Every surface before this one was chosen for being ripe. This one was chosen for
being the worst page in the product: measured on production, `/workshop/models`
is **144 requests, 20,520 kB, 6,181 kB transferred, 32 seconds** — a list of
agents that loads slower than a conversation, against a budget of ~2 MB and two
seconds.

PLAIN HTML ON PURPOSE. Not one style attribute, not one class. Alexander,
2026-08-01: "before adding any style or start.style get things working as pure
html and then I'll review... Don't go reinventing things." Structure is the thing
a review can judge; paint on top of a wrong structure hides the wrongness. The
styling pass comes after that review, and either lifts what the Svelte page
already has or uses the framework — it does not invent a third look.

## The payload, measured on a production snapshot rather than reasoned about

The first version of this docstring blamed agent avatars, with arithmetic. The
snapshot in `tools/db_snapshots/` refuted it in one query: of **324 agents**, only
**16** carry a data URI, all agent `meta` totals **868 kB**, and the whole `model`
table is **1,114 kB**. That is the third inference in this migration that read
perfectly and measured false, after the 22 MB WASM and the markdown libraries.

**What is actually large is the owner, repeated.** `GET /api/v1/models/` returns
`list[ModelUserResponse]`, which nests the owner's entire `UserResponse` in every
row. Twenty-one of that instance's thirty-two users carry a base64 avatar; those
users hold **120 kB** between them, and serialized once per agent they own they
become **2,511 kB** in a single response — the same handful of images, twenty-one
times over. The legacy page then renders none of them: the row shows "By {name}"
as text, so every one of those bytes is downloaded, parsed, and dropped.

This page carries what it renders. The row context holds a name string, and the
owner's picture is never serialized, so that cost is not reduced here — it is
absent. That is the fragment path's structural advantage over an island, and it
is the first place in this migration where it shows up as bytes rather than lines.

Agent avatars are still served by URL rather than inlined, for the sixteen that
have one: the template points at `/pages/workshop/agents/avatar/{id}` with the
content hash in the query and a year of `immutable`, so each downloads once per
version instead of once per page load. Worth doing and cheap — but it is a minor
win, and calling it the fix would repeat the mistake at the top of this comment.

The stored format is separately wrong — PNG at 250x250 for a 44px slot — and that
is the editor's problem, with its own before-and-after and a migration.

## Everything else follows the convention

It calls `routers/models.py` directly rather than round-tripping our own API,
which matters more here than usual: `get_models` returns a DIFFERENT list per
role — every model for an admin, writable ones for a facilitator, own ones for
everyone else. Reimplementing that filter is exactly the authorization
restatement this migration exists to delete, and getting it wrong leaks other
people's agents.

Search and the open folder live in the URL, so the state is shareable, the back
button works, and there is no client-side array to fall out of step with the
server's. That is also why neither needs a script. The folders are the agents'
own tags; `agent_folders.py` holds their rules.

A CHANGE THAT IS NOT SAFE YET IS ANSWERED WITH A QUESTION. "Label as" with no folder
named, a delete nobody confirmed, a rename onto a folder that exists: each is the
same POST as the change itself, less the part that settles it, and the server
answers with the page and one `<dialog open>` that asks for that part. So no address
and no missed script can skip the question, and its counts are the server's own.

AN AGENT WHOSE MODEL IS GONE says so on its card. What is gone, and what may move,
is `utils/gone_models.py`'s alone; this page puts it in words.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import secrets
from collections import Counter
from typing import Literal, get_args
from urllib.parse import quote

from fastapi import HTTPException, Request, status
from fastapi.responses import RedirectResponse
from pydantic import TypeAdapter, ValidationError

from sage_is_ai.config import AGENT_REPLACEMENT
from sage_is_ai.env import ENABLE_EMBED
from sage_is_ai.pages.agent_folders import (
    clean,
    folders_of,
    inside,
    parent,
    rewrite,
    shown,
    tree,
)
from sage_is_ai.pages.i18n import lang_query, translator
from sage_is_ai.pages.templates import render
from sage_is_ai.utils import gone_models

__all__ = [
    "AgentVerb",
    "AgentView",
    "FolderVerb",
    "ModelVerb",
    "render_agents",
    "run_action",
    "run_folder_action",
    "run_model_action",
    "export_agents",
    "share_agent",
    "import_agents",
    "avatar_bytes",
    "AVATAR_CACHE",
]

# A year, and immutable, because the version token in the URL changes whenever
# the stored image does. Same trick `shell.asset_url()` uses, and the same reason
# SvelteKit can do it to `_app/immutable`: a URL that changes with its content
# never needs revalidating.
AVATAR_CACHE = "public, max-age=31536000, immutable"

_DATA_PREFIX = "data:"


def _can_edit(user, model) -> bool:
    """Whether this reader may edit this agent.

    Uses the backend's own `has_access` rather than restating the rule the
    Svelte row restates. That component reads
    `model.access_control.write.group_ids.some(...)` directly, which is both a
    second copy of the policy and a crash waiting for the first agent whose
    `access_control` is null — the audit behind this migration counted 142 such
    restatements in the frontend and this is one of them.
    """
    from sage_is_ai.utils.access_control import has_access

    if user.role == "admin" or model.user_id == user.id:
        return True
    return has_access(user.id, "write", model.access_control)


def _avatar(model, base: str, lang: str) -> str:
    """Where the browser should fetch this agent's picture.

    A stored value that is already a URL is left alone — that is the default
    `/static/icons/favicon.png` and any operator who typed a real address. Only a
    data URI is redirected through our own route, because only a data URI is the
    problem.

    The version token is the first eight hex of the content hash, so editing an
    avatar changes the URL and the year-long cache cannot serve the old one.
    """
    raw = (getattr(model, "meta", None) and model.meta.profile_image_url) or ""
    if not raw.startswith(_DATA_PREFIX):
        return raw
    token = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    # No locale on this URL. An image has no language, and adding one would give
    # the same bytes 56 addresses and 56 cache entries.
    return f"{base}/avatar/{quote(model.id, safe='')}?v={token}"


def _decode(raw: str) -> tuple[bytes, str]:
    """A `data:` URI as bytes and a content type.

    Refuses anything that is not base64 image data rather than guessing. The
    stored value is written by our own editor today, but it is a database column
    an operator can reach, so it is treated as input.
    """
    try:
        header, payload = raw.split(",", 1)
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No image")

    if not header.startswith(_DATA_PREFIX) or ";base64" not in header:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No image")

    media = header[len(_DATA_PREFIX) : header.index(";")] or "application/octet-stream"
    # An image content type only. Serving whatever a data URI claims would turn a
    # database column into a way to serve HTML from our own origin.
    if not media.startswith("image/"):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No image")

    try:
        return base64.b64decode(payload, validate=True), media
    except (binascii.Error, ValueError):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No image")


def _visible(user, agent_id: str = ""):
    """The agents this reader may see, straight from the API handler.

    `get_models` accepts an `id` argument and ignores it, so filtering happens
    here rather than being passed down. That is deliberate: the handler is the
    one place that knows an admin sees everything, a facilitator sees what they
    can write, and everyone else sees their own. Asking a second question of the
    table would be a second copy of that rule.
    """
    from sage_is_ai.routers.models import get_models

    return get_models(user=user)


def _chat_only(user, listed) -> list:
    """The agents this reader may chat with but not edit, less the archived ones.

    Shown in Favorites alone, or a team favorite would reach nobody but its owner
    and the admins. Never handed to `_find`: an export carries the system prompt.
    """
    from sage_is_ai.models.models import Models

    if user.role == "admin":
        return []
    known = {m.id for m in listed}
    readable = Models.get_models_by_user_id(user.id, "read")
    return [
        m
        for m in readable
        if m.is_active and m.id not in known and not getattr(m.meta, "hidden", False)
    ]


def _ui(user) -> dict:
    """The person's own interface settings, read now. `pinnedModels` in here is
    the one list of stars: the chat's picker and sidebar read it too."""
    from sage_is_ai.models.users import Users

    person = Users.get_user_by_id(user.id)
    return dict((person and person.settings and person.settings.ui) or {})


def _site_agents() -> set[str]:
    """The agents other websites show, by the rule their tickets are minted with."""
    from sage_is_ai.models.sites import Sites
    from sage_is_ai.routers.embed import agent_for

    if not ENABLE_EMBED:
        return set()
    return {
        agent_id
        for site in Sites.all()
        if site.is_active
        for agent_id in site.agents
        if agent_for(site, agent_id)
    }


# Rows per page. Twenty-four divides evenly by 1, 2 and 3, so a page never ends
# with a half-empty row at any of the column counts the list uses.
PAGE_SIZE = 24

# The row actions, declared ONCE. The route annotates its path parameter with
# this, so FastAPI refuses an off-list verb with a 422 before any handler runs,
# and `run_action` builds its dispatch table against the same tuple.
#
# Archive, star and team come as pairs that SET a state, never as a flip: a stale
# page or a second press cannot do the opposite of what its button said. Undo is
# the other half of the pair.
AgentVerb = Literal[
    "toggle", "clone", "delete",
    "archive", "restore", "star", "unstar", "team", "unteam",
    "label", "unlabel", "move", "putback", "share",
]  # fmt: skip

# What can be done to the open folder. Undo is here for one agent's label too: they
# all write tags, so one undo puts tags back.
FolderVerb = Literal["rename", "delete", "undo"]

# What an admin does about models that are gone: name the replacement, move the agents
# now, and undo that move.
ModelVerb = Literal["name", "move", "undo"]

# What Undo sends back: each agent's tags before and after the change it undoes.
_WAS = TypeAdapter(dict[str, tuple[list[str], list[str]]])
# And for a move to another model: when each agent moved.
_MOVED = TypeAdapter(dict[str, int])

_UNDO = {
    "archive": "restore",
    "restore": "archive",
    "star": "unstar",
    "unstar": "star",
    "team": "unteam",
    "unteam": "team",
}

# Archived is the old Hide: the same `meta.hidden` the chat's picker leaves out.
# `lost` has no chip of its own: the line about models that are gone leads there.
AgentView = Literal["favorites", "all", "archived", "lost"]


def _check_verbs(handlers: dict) -> None:
    """Refuse to serve a verb table that disagrees with `AgentVerb`.

    Two lists that must agree is a defect waiting for whoever adds the fifth
    verb. This makes the disagreement impossible to ship: a verb in the type
    with no handler, or a handler for a verb the type will never deliver, raises
    here — on the first request, in the logs, naming both sides — rather than
    doing the wrong thing quietly.
    """
    declared, implemented = set(get_args(AgentVerb)), set(handlers)
    if declared != implemented:
        raise RuntimeError(
            "agents verb table disagrees with AgentVerb: "
            f"declared-not-implemented={sorted(declared - implemented)}, "
            f"implemented-not-declared={sorted(implemented - declared)}"
        )


def _url(
    base: str,
    locale: str,
    *,
    q: str = "",
    tag: str = "",
    view: str = "all",
    page: int = 1,
) -> str:
    """Every internal link on this page, built in one place.

    The template used to concatenate query strings itself, which meant escaping
    `&` by hand in five places and getting the order right each time. One helper
    is one thing to be wrong, and it is also what guarantees a reader keeps their
    locale, their search AND their tag when they press Next — losing any of the
    three is the bug this page is otherwise wide open to.
    """
    from urllib.parse import urlencode

    params = {"lang": locale}
    if q:
        params["q"] = q
    if tag:
        params["tag"] = tag
    if view != "all":
        params["view"] = view
    if page > 1:
        params["page"] = str(page)
    return f"{base}?{urlencode(params)}"


async def render_agents(
    request: Request,
    user,
    *,
    base: str = "/pages/workshop/agents",
    query: str = "",
    tag: str = "",
    view: AgentView = "all",
    page: int = 1,
    message: str = "",
    undo: str = "",
    was: dict | None = None,
    was_in: str = "",
    moved: bool = False,
    ask: tuple[str, str] = ("", ""),
    question: dict | None = None,
) -> str:
    """Build the context; `templates/agents.html` decides how it looks.

    `was` is what an Undo of tags sends back, and `was_in` the folder it returns to
    when the change took the reader out of it. `moved` has the address bar follow, for
    an action that may land them elsewhere. `ask` is a question to put, and what it is
    about; `question` is one already in words."""
    _ = translator(request)
    lang = lang_query(request)
    locale = lang.split("=", 1)[1]

    models = await _visible(user)
    chat_only = _chat_only(user, models)
    chat_only_ids = {m.id for m in chat_only}
    stars = set(_ui(user).get("pinnedModels") or [])
    on_sites = _site_agents()
    watch = gone_models.last_look()
    about_models = {
        m.id: said
        for m in models
        if _can_edit(user, m) and (said := _about_its_model(_, request, m, watch, user))
    }

    # Every view is filtered the same way, so each count is what its view shows.
    needle = query.strip().lower()
    lists = {name: [] for name in get_args(AgentView)}
    seen = [*models, *chat_only]
    for m in seen:
        meta = m.meta
        description = (getattr(meta, "description", None) or "").strip()
        owner = (m.user and m.user.name) or ""
        if needle and needle not in f"{m.name} {m.id} {description} {owner}".lower():
            continue
        if m.id in about_models:
            lists["lost"].append(m)
        if getattr(meta, "hidden", False):
            lists["archived"].append(m)
            continue
        if m.id not in chat_only_ids:
            lists["all"].append(m)
        if m.id in stars or getattr(meta, "team_favorite", False):
            lists["favorites"].append(m)

    # The folders of the agents in All, so a folder never names one a reader may not
    # list. A search changes the counts and leaves the tree, or it would fold up.
    folders = tree(m for m in models if not getattr(m.meta, "hidden", False))
    held = Counter(path for m in lists["all"] for path in folders_of(m))
    listed = [m for m in lists["all"] if tag in folders_of(m)] if tag else lists[view]

    rows = []
    for m in listed:
        meta = m.meta
        description = (getattr(meta, "description", None) or "").strip()
        hidden = bool(getattr(meta, "hidden", False))
        team = bool(getattr(meta, "team_favorite", False))
        starred = m.id in stars
        author = (m.user and (m.user.name or m.user.email)) or _("Deleted User")
        rows.append(
            {
                "id": m.id,
                "name": m.name,
                "description": description or m.id,
                # `By {{name}}` is an existing catalog key; interpolating here
                # rather than in the template keeps every sentence in one place.
                "author": _("By {{name}}", {"name": author}),
                "avatar": _avatar(m, base, lang),
                "is_active": bool(m.is_active),
                "hidden": hidden,
                "chat_only": m.id in chat_only_ids,
                "folders": [shown(path) for path in folders_of(m)],
                # Its editors' business, not every reader's.
                "on_site": m.id in on_sites and m.id not in chat_only_ids,
                "can_edit": _can_edit(user, m),
                "model": about_models.get(m.id),
                "edit_url": _edit_url(m.id),
                "open_url": _open_url(m.id),
                "toggle_label": _("Disable") if m.is_active else _("Enable"),
                "archive_verb": "restore" if hidden else "archive",
                "archive_label": _("Bring back") if hidden else _("Archive"),
                "starred": starred,
                "star_label": _("Remove from favorites")
                if starred
                else _("Add to favorites"),
                "delete_ask": _("Delete {{name}}?", {"name": m.name}),
                "team": team,
                "team_verb": "unteam" if team else "team",
                "team_label": _("Remove from team favorites")
                if team
                else _("Make a team favorite"),
            }
        )

    # Page AFTER filtering, so the count and the pager describe what the reader
    # is actually looking at. Paging before filtering would show "page 2 of 3"
    # over a search that matched two things.
    total = len(rows)
    pages = max(1, -(-total // PAGE_SIZE))  # ceiling division
    # Clamp rather than 404. A stale bookmark to page 9 of a list that shrank
    # should show the last page, not an error — the reader did nothing wrong.
    page = min(max(1, page), pages)
    visible = rows[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]

    def url(**kw):
        return _url(base, locale, **{"q": query, "tag": tag, "view": view, **kw})

    # The query string a row action posts to, so its answer is the same place.
    state = _url("", locale, q=query, tag=tag, view=view, page=page)
    undo_state = _url("", locale, q=query, tag=was_in or tag, view=view, page=page)

    def folder(path):
        return {
            "path": path,
            "name": path.rpartition("/")[2],
            "shown": shown(path),
            "depth": path.count("/"),
            # Nothing, not a 0, for a folder that only holds other folders.
            "count": held[path] or "",
            "href": url(tag=path),
            "current": path == tag,
        }

    return render(
        "agents.html",
        base=base,
        lang=lang,
        message=message,
        undo_url=undo and f"{base}/{undo}{undo_state}",
        undo_label=_("Undo"),
        was=json.dumps(was) if was else "",
        ask=question
        or _question(_, *ask, user=user, seen=seen, folders=folders, tag=tag),
        replacement=_about_replacement(_, watch, about_models, url)
        if user.role == "admin"
        else None,
        putback_label=_("Put back"),
        state=state,
        address=f"{base}{state}" if moved else "",
        query=query,
        tag=tag,
        view=view,
        folders=[folder(path) for path in folders],
        folders_label=_("Folders"),
        # The way up from the open folder, itself included, and the way down.
        trail=[folder(path) for path in folders if tag and inside(tag, path)],
        subfolders=[folder(path) for path in folders if tag and parent(path) == tag],
        subfolders_label=_("Folders in here"),
        can_change=bool(tag) and bool(_reach(user, seen, tag)[0]),
        rename_label=_("Rename"),
        rename_hint=_("Rename or move this folder"),
        delete_folder_hint=_("Delete this folder; its agents stay"),
        label_label=_("Label as"),
        unlabel_label=_("Remove from this folder"),
        move_label=_("Move to"),
        views=[
            {
                "key": name,
                "label": label,
                "icon": icon,
                "count": len(lists[name]),
                "href": url(view=name, tag=""),
                "current": name == view and not tag,
            }
            for name, label, icon in (
                ("favorites", _("Favorites"), "star"),
                ("all", _("All"), "menu-lines"),
                ("archived", _("Archived"), "archive-box"),
            )
        ],
        views_label=_("Views"),
        view_note={
            "favorites": _("Your stars, and the ones chosen for the team."),
            "archived": _(
                "Out of every list for everyone. Chats and websites that use these agents keep working."
            ),
            "lost": _("Agents whose model is gone or missing, and agents that moved."),
        }.get(view, ""),
        team_favorite_label=_("Team favorite"),
        disabled_label=_("Disabled"),
        on_site_label=_("Used on a website"),
        delete_note=_(
            "Delete removes the agent for good. Archive takes it out of every list and keeps it."
        ),
        cancel_label=_("Cancel"),
        clear_url=url(q=""),
        agents=visible,
        # The pager. Rendered only when there is more than one page, so a small
        # instance never sees paging machinery it does not need.
        page=page,
        pages=pages,
        pager=[
            {"n": n, "href": url(page=n), "current": n == page}
            for n in range(1, pages + 1)
        ]
        if pages > 1
        else [],
        prev_url=url(page=page - 1) if page > 1 else "",
        next_url=url(page=page + 1) if page < pages else "",
        prev_label=_("Previous"),
        next_label=_("Next"),
        showing_label=_(
            "Showing {{from}}-{{to}} of {{count}}",
            {
                "from": (page - 1) * PAGE_SIZE + 1 if total else 0,
                "to": (page - 1) * PAGE_SIZE + len(visible),
                "count": total,
            },
        ),
        is_admin=user.role == "admin",
        # An admin's way to an agent's prompt and its settings for other sites.
        embed_base="/pages/admin/agent-embed" if ENABLE_EMBED and user.role == "admin" else "",
        embed_label=_("Embed"),
        # The community link renders only when the instance has the feature on,
        # matching the legacy page. Read from app config rather than assumed,
        # because a zero-egress Rootstock turns it off and a dead outbound link
        # on an air-gapped deployment is worse than no link.
        community=bool(
            getattr(request.app.state.config, "ENABLE_COMMUNITY_SHARING", False)
        ),
        community_url=request.app.state.config.COMMUNITY_HUB_URL,
        community_heading=_("Sage.is AI Community"),
        community_label=_("Discover your next agent"),
        share_label=_("Share"),
        share_file_label=_("Download the file"),
        heading_count=_("1 agent")
        if len(rows) == 1
        else _("{{count}} agents", {"count": len(rows)}),
        search_label=_("Search agents"),
        search_action=_("Search"),
        clear_label=_("Clear"),
        create_label=_("New Agent"),
        edit_label=_("Edit"),
        actions_label=_("Actions"),
        copy_link_label=_("Copy Link"),
        clone_label=_("Clone"),
        export_label=_("Export"),
        delete_label=_("Delete"),
        import_label=_("Import Agents"),
        export_all_label=_("Export Agents"),
        export_count=len(models),
        empty_label=_("No agent matches that search.")
        if needle
        else _("No agent is in this folder itself.")
        if tag
        else {
            "favorites": _("No favorites yet. Press the star on an agent."),
            "archived": _("Nothing is archived."),
            "lost": _("Every agent has its model."),
        }.get(view, _("No agents yet.")),
    )


def _about_its_model(_, request, agent, watch, user) -> dict | None:
    """What an agent's card says about its model, for those who may edit it: that it is
    gone and what happens next, or that the agent moved. Nothing when all is well."""
    note = gone_models.past(agent)
    if gone_models.is_lost(agent, watch):
        gone = gone_models.state_of(agent, watch) == "gone"
        # What holds it back for good comes first, then what the timer waits for.
        why = gone_models.why_it_stays(
            request, agent, watch, by_admin=True
        ) or gone_models.why_it_stays(request, agent, watch)
        return {
            "lost": True,
            "title": _("Its model is gone") if gone else _("Its model is missing"),
            "name": agent.base_model_id,
            "note": _(why) if why else _("It moves at the next check."),
        }
    if not note or note.undone:
        return None
    names = {"new": note.now.model, "old": note.was.model}
    back = watch.state(note.was.model) == "here"
    return {
        "lost": False,
        "title": _("Moved to {{new}}, because {{old}} is gone", names),
        "note": _("{{old}} is back.", names) if back else "",
        "put_back": back and user.role == "admin",
    }


def _about_replacement(_, watch, about_models, url) -> dict:
    """The admins' line: how many agents lost their model, where they go, and what can
    be done about it."""
    lost = sum(said["lost"] for said in about_models.values())
    moved = len(about_models) - lost
    counts = []
    if lost:
        counts.append(
            _("Agents whose model is gone or missing: {{count}}.", {"count": lost})
        )
    if moved:
        counts.append(_("Moved to another model: {{count}}.", {"count": moved}))
    effort = watch.replacement.get("reasoning_effort")
    if not watch.to:
        to = _("No replacement is named, so nothing moves.")
    elif watch.state(watch.to) != "here":
        to = _(
            "{{model}} is the replacement and is not offered now, so nothing moves.",
            {"model": watch.to},
        )
    elif effort:
        to = _(
            "When a model is gone, its agents move to {{model}}, thinking: {{effort}}.",
            {"model": watch.to, "effort": effort},
        )
    else:
        to = _(
            "When a model is gone, its agents move to {{model}}.", {"model": watch.to}
        )
    return {
        "heading": _("Agents whose model is gone"),
        "counts": " ".join(counts),
        "to": to,
        # What needs an admin now, against what is only good to know.
        "warns": bool(lost or (watch.to and watch.state(watch.to) != "here")),
        "show_url": url(view="lost", tag="", q="") if counts else "",
        "show_label": _("Show them"),
        "can_move": bool(lost and watch.to),
        "move_label": _("Move them now"),
        "name_label": _("Change the replacement")
        if watch.to
        else _("Name a replacement"),
    }


def _reach(user, models, folder: str) -> tuple[list, int]:
    """Who a change to this folder touches: the agents this person may edit, and how
    many of the ones they can see it must leave alone."""
    held = [m for m in models if any(inside(p, folder) for p in folders_of(m))]
    mine = [m for m in held if _can_edit(user, m)]
    return mine, len(held) - len(mine)


def _question(_, kind: str, about: str, *, user, seen, folders, tag) -> dict:
    """What the dialog says, or nothing. `about` is the agent for a label, a move or
    a share, and the name typed so far for a rename or a merge.

    A count sits after its words, so no sentence has to agree with a number."""
    if not kind:
        return {}
    if kind in ("label", "move"):
        agent = _pick(seen, about)
        title, submit = {
            "label": ("Label {{name}} as", _("Label")),
            "move": ("Move {{name}} to", _("Move")),
        }[kind]
        return {
            "kind": kind,
            # Its menu has closed over the entry that was pressed; the menu's button
            # is what a reader can come back to.
            "return": f"agents-menu-{agent.id}",
            "title": _(title, {"name": agent.name}),
            "action": f"{kind}/{quote(agent.id)}",
            "choices": [
                {"path": path, "shown": shown(path)}
                for path in folders
                if path not in folders_of(agent)
            ],
            "choices_label": _("Folders"),
            "filter_label": _("Find a folder"),
            "field": {"label": _("New folder"), "value": ""},
            "hint": _("A / puts it inside another: Sales/Leads"),
            "submit": submit,
            "cancel": _("Cancel"),
        }

    if kind == "share":
        agent = _pick(seen, about)
        return {
            "kind": kind,
            "return": f"agents-menu-{agent.id}",
            "title": _("Share {{name}}", {"name": agent.name}),
            "facts": [
                _("The link works for the people here who may already use it."),
                _(
                    "The file is for another box: an admin there imports it on the Agents page. Nothing leaves here until you send it."
                ),
                _(
                    "In the file: name, picture, description, instructions, suggested prompts, settings and the name of its model. The instructions go word for word, so read them first."
                ),
                _(
                    "Not in the file: knowledge, tools, custom parameters, folders, website settings, who may use it and who owns it."
                ),
            ],
            "link": _open_url(agent.id),
            "file": f"share/{quote(agent.id)}",
            "cancel": _("Cancel"),
        }

    mine, left = _reach(user, seen, tag)
    archived = sum(bool(getattr(m.meta, "hidden", False)) for m in mine)
    below = {p for p in tree(mine) if inside(p, tag) and p != tag}
    here = {"folder": shown(tag), "other": shown(about)}
    title, note, inner, submit = {
        "rename": (
            _("Rename or move {{folder}}", here),
            "",
            _("Folders inside it that go along: {{count}}", {"count": len(below)}),
            _("Rename"),
        ),
        "merge": (
            _("{{other}} already exists", here),
            _("{{folder}} and {{other}} become one folder.", here),
            _("Folders inside it that go along: {{count}}", {"count": len(below)}),
            _("Put them together"),
        ),
        "delete": (
            _("Delete the folder {{folder}}?", here),
            _("The agents stay. Only the label comes off them."),
            _("Folders inside it that go too: {{count}}", {"count": len(below)}),
            _("Delete folder"),
        ),
    }[kind]
    facts = [_("Agents that change: {{count}}", {"count": len(mine)})]
    if archived:
        facts.append(_("Of these, archived: {{count}}", {"count": archived}))
    if below:
        facts.append(inner)
    if left:
        facts.append(
            _("Left alone, because you may not edit them: {{count}}", {"count": left})
        )
    return {
        "kind": kind,
        "return": f"agents-folder-{'delete' if kind == 'delete' else 'rename'}",
        "title": title,
        "note": note,
        "facts": facts,
        "action": "folders/delete" if kind == "delete" else "folders/rename",
        "field": {"label": _("Name"), "value": about or tag}
        if kind == "rename"
        else None,
        "hint": _("A / puts it inside another: Sales/Leads"),
        # What settles it: the answer to a merge names the folder again.
        "settled": {} if kind == "rename" else {"to": about, "sure": "1"},
        "submit": submit,
        "danger": kind == "delete",
        "cancel": _("Cancel"),
    }


def _open_url(agent_id: str) -> str:
    return f"/?models={quote(agent_id, safe='')}"


def _edit_url(agent_id: str) -> str:
    return f"/workshop/models/edit?id={quote(agent_id, safe='')}"


async def _standing(user, folder: str) -> str:
    """This folder if it still stands, else the nearest one above it that does, or
    nothing: that is All."""
    listed = await _visible(user)
    left = tree(m for m in listed if not getattr(m.meta, "hidden", False))
    while folder and folder not in left:
        folder = parent(folder)
    return folder


async def run_action(
    request: Request, user, agent_id: str, verb: str, to: str = "", **place
) -> str | RedirectResponse:
    """Run one row action through the API handler, then re-render the page. A copy
    answers with the way to its editor instead.

    Every action has the same shape — call, catch, report, re-render — so they
    share it, the way `sprigs_panel.run_action` does. The handlers own the
    permission checks (owner, group writer, or admin) and raise the same refusal
    they raise for the JSON API; turning that into a sentence on the page instead
    of an error document is the only difference a page is entitled to make.

    `verb` is a `Literal` at the route, so FastAPI refuses anything off-list
    before this runs and there is no unknown-verb branch to write.

    `place` is the view, search, tag and page the reader was in, handed back to
    `render_agents` so an action answers with the list it was pressed on.
    """
    from sage_is_ai.constants import ERROR_MESSAGES
    from sage_is_ai.models.models import ModelForm, Models
    from sage_is_ai.models.users import Users
    from sage_is_ai.routers.models import (
        create_new_model,
        delete_model_by_id,
        toggle_model_by_id,
        update_model_by_id,
        update_tags,
    )

    _ = translator(request)
    to, was, ask, opens = clean(to), {}, ("", ""), ""
    here = place["tag"]

    async def _toggle():
        agent = await toggle_model_by_id(request=request, id=agent_id, user=user)
        said = "{{name}} is enabled." if agent.is_active else "{{name}} is disabled."
        return _(said, {"name": agent.name})

    async def _delete():
        agent = await _find(user, agent_id)
        await delete_model_by_id(request=request, id=agent_id, user=user)
        return _("Deleted {{name}}", {"name": agent.name})

    async def _form():
        model = await _find(user, agent_id)
        return ModelForm(
            **model.model_dump(exclude={"user", "updated_at", "created_at"})
        )

    async def _mark(key: str, on: bool, said: str) -> str:
        """Set one flag in the agent's `meta`, saved the way the editor saves."""
        form = await _form()
        form.meta = type(form.meta)(**{**form.meta.model_dump(), key: on})
        await update_model_by_id(
            request=request, id=agent_id, form_data=form, user=user
        )
        return _(said, {"name": form.name})

    async def _archive():
        said = await _mark("hidden", True, "{{name}} is archived.")
        if agent_id in _site_agents():
            said += " " + _("Its website keeps working.")
        return said

    async def _restore():
        return await _mark("hidden", False, "{{name}} is back.")

    async def _team(on: bool, said: str) -> str:
        # The API handler drops the flag from anyone else's save without a word;
        # a person who asked for it by name is told.
        _admins_only(user)
        return await _mark("team_favorite", on, said)

    async def _star(on: bool, said: str) -> str:
        """The person's own list. Read and saved with nothing awaited between, and
        only `pinnedModels` differs: a save replaces the whole of `ui`."""
        listed = await _visible(user)
        agent = _pick([*listed, *_chat_only(user, listed)], agent_id)
        ui = _ui(user)
        pins = ui.get("pinnedModels") or []
        if on and agent_id in pins:
            return _(said, {"name": agent.name})  # already there: it keeps its place
        ui["pinnedModels"] = [p for p in pins if p != agent_id] + [agent_id] * on
        if not Users.update_user_settings_by_id(user.id, {"ui": ui}):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST, ERROR_MESSAGES.USER_NOT_FOUND
            )
        return _(said, {"name": agent.name})

    async def _clone():
        nonlocal opens
        form = await _form()
        # A copy needs a free id: helper-copy, then helper-copy-2. `create_new_model`
        # refuses a taken one, so nothing is ever written over.
        first = f"{form.id}-copy"
        form.id, n = first, 1
        while Models.get_model_by_id(form.id):
            n += 1
            form.id = f"{first}-{n}"
        form.name = f"{form.name} (copy)"
        form.meta = type(form.meta)(
            **{**form.meta.model_dump(), "team_favorite": False}
        )
        await create_new_model(request=request, form_data=form, user=user)
        opens = _edit_url(form.id)
        return ""

    async def _mine():
        agent = await _find(user, agent_id)
        if not _can_edit(user, agent):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, ERROR_MESSAGES.ACCESS_PROHIBITED
            )
        return agent

    async def _file(change, said: str) -> str:
        """Put the agent in folder `to`, or ask which when none is named."""
        nonlocal was, ask
        agent = await _mine()
        if not to:
            ask = (verb, agent_id)
            return ""
        was = await update_tags(request, user, [agent_id], change)
        if not was:
            said = "{{name}} is in {{folder}} already."
        return _(said, {"name": agent.name, "folder": shown(to)})

    async def _label():
        return await _file(
            lambda _id, names: names
            if to in map(clean, names)
            else [*names, to],
            "{{name}} is now also in {{folder}}.",
        )

    async def _unlabel():
        nonlocal was
        agent = await _mine()
        was = await update_tags(
            request,
            user,
            [agent_id],
            lambda _id, names: rewrite(names, here, "", below=False) if here else names,
        )
        if not was:
            return _("{{name}} is not in this folder.", {"name": agent.name})
        place["tag"] = await _standing(user, here)
        return _(
            "{{name}} is out of {{folder}}.",
            {"name": agent.name, "folder": shown(here)},
        )

    async def _move():
        if here not in folders_of(await _find(user, agent_id)):
            return _("Open a folder this agent is in, then move it.")
        return await _file(
            lambda _id, names: rewrite(names, here, to, below=False),
            "{{name}} moved to {{folder}}.",
        )

    async def _share():
        nonlocal ask
        await _find(user, agent_id)
        ask = (verb, agent_id)
        return ""

    async def _put_back():
        agent = await _find(user, agent_id)
        _admins_only(user)
        watch = await gone_models.check(request)
        if not await gone_models.put_back(request, {agent_id: None}, watch):
            return _("{{name}} stays: its old model is not offered now, or the agent was changed since.", {"name": agent.name})
        return _("{{name}} has its old model again.", {"name": agent.name})

    # A table, not a chain. The previous version ended in a bare `else: # clone`,
    # so adding a fifth verb to AGENT_VERBS would have silently CLONED the agent
    # rather than failing — a wrong mutation, not a skipped one. Looking one up
    # cannot do that: an unhandled verb raises KeyError, and `_check_verbs()`
    # below turns even that into a boot failure.
    handlers = {
        "toggle": _toggle,
        "delete": _delete,
        "clone": _clone,
        "archive": _archive,
        "restore": _restore,
        "star": lambda: _star(True, "{{name}} is in your favorites."),
        "unstar": lambda: _star(False, "{{name}} is out of your favorites."),
        "team": lambda: _team(True, "{{name}} is a team favorite."),
        "unteam": lambda: _team(False, "{{name}} is no longer a team favorite."),
        "label": _label,
        "unlabel": _unlabel,
        "move": _move,
        "putback": _put_back,
        "share": _share,
    }
    _check_verbs(handlers)

    undo = f"{_UNDO[verb]}/{quote(agent_id)}" if verb in _UNDO else ""
    try:
        message = await handlers[verb]()
    except HTTPException as exc:
        message, undo = str(exc.detail), ""
    if opens:
        # Outside `/pages/`, so Startr Swap goes there rather than swapping it in.
        return RedirectResponse(opens, status.HTTP_303_SEE_OTHER)
    return await render_agents(
        request,
        user,
        message=message,
        undo="folders/undo" if was else undo,
        was=was,
        was_in=here,
        moved=verb == "unlabel" and bool(was),
        ask=ask,
        **place,
    )


async def run_folder_action(
    request: Request,
    user,
    verb: FolderVerb,
    *,
    to: str = "",
    sure: bool = False,
    was: str = "",
    **place,
) -> str:
    """Rename, delete or undo, on the folder the reader has open (`place["tag"]`)."""
    from sage_is_ai.routers.models import update_tags

    _ = translator(request)
    folder, to = place["tag"], clean(to)

    def page(message: str = "", **more):
        return render_agents(request, user, message=message, **{**place, **more})

    if verb == "undo":
        try:
            back = _WAS.validate_json(was)
        except ValidationError:
            return await page(_("Nothing to undo."))
        # Only where the tags are still the ones this change left behind.
        done = await update_tags(
            request,
            user,
            back,
            lambda id, now: back[id][0] if now == back[id][1] else now,
        )
        said, kept = _("Undone."), len(back) - len(done)
        if kept:
            said += " " + _(
                "Changed since, and left as they are: {{count}}.", {"count": kept}
            )
        return await page(said, tag=await _standing(user, folder), moved=True)

    models = await _visible(user)
    mine, left = _reach(user, [*models, *_chat_only(user, models)], folder)
    if not mine:
        return await page(_("No agent you may edit is in this folder."))

    if verb == "delete":
        if not sure:
            return await page(ask=("delete", ""))
        to, said = "", _("The folder {{folder}} is deleted.", {"folder": shown(folder)})
    else:
        if not to:
            return await page(ask=("rename", ""))
        if to == folder:
            return await page(_("It has that name already."), ask=("rename", to))
        if inside(to, folder):
            return await page(
                _("A folder cannot go inside itself."), ask=("rename", to)
            )
        if not sure and to in tree(models):
            return await page(ask=("merge", to))
        said = _(
            "{{folder}} is now {{other}}.",
            {"folder": shown(folder), "other": shown(to)},
        )

    done = await update_tags(
        request, user, [m.id for m in mine], lambda _id, now: rewrite(now, folder, to)
    )
    said += " " + _("Agents changed: {{count}}.", {"count": len(done)})
    left += len(mine) - len(done)
    if left:
        said += " " + _("Left alone: {{count}}.", {"count": left})
    return await page(
        said,
        undo="folders/undo" if done else "",
        was=done,
        was_in=folder,
        tag=await _standing(user, to or parent(folder)),
        moved=True,
        page=1,
    )


async def run_model_action(
    request: Request,
    user,
    verb: ModelVerb,
    *,
    to: str = "",
    effort: gone_models.Effort = "",
    sure: bool = False,
    was: str = "",
    **place,
) -> str:
    """Name the replacement, move the agents to it now, or undo that move. Admins
    only: this changes other people's agents. Every answer rests on a look made now."""
    _ = translator(request)

    def page(message: str = "", **more):
        return render_agents(request, user, message=message, **{**place, **more})

    try:
        _admins_only(user)
    except HTTPException as exc:
        return await page(str(exc.detail))

    if verb == "undo":
        try:
            back = _MOVED.validate_json(was)
        except ValidationError:
            return await page(_("Nothing to undo."))
        done = await gone_models.put_back(request, back)
        said, kept = _("Undone."), len(back) - len(done)
        if kept:
            said += " " + _(
                "Changed since, and left as they are: {{count}}.", {"count": kept}
            )
        return await page(said)

    if verb == "name":
        connections = await gone_models.look(request)
        offered = gone_models.choices(connections)
        if not sure:
            return await page(question=_which_replacement(_, offered))
        if to and to not in offered:
            return await page(
                _("{{model}} is not offered now, so nothing changed.", {"model": to}),
                question=_which_replacement(_, offered),
            )
        AGENT_REPLACEMENT.change(
            lambda _was: {"model": to, "reasoning_effort": effort if to else ""}
        )
        await gone_models.check(request, connections)
        return await page(
            _("{{model}} is the replacement now.", {"model": to})
            if to
            else _("No replacement is named, so nothing moves.")
        )

    watch = await gone_models.check(request)
    # The answer has to name the model the question named: another admin may have
    # changed it in between.
    if not (sure and watch.to and to == watch.to):
        plan = gone_models.plan(request, watch, by_admin=True)
        return await page(question=_move_now(_, watch, plan))
    done = await gone_models.move_agents(request, watch, by_admin=True)
    left = sum(gone_models.is_lost(agent, watch) for agent in gone_models.agents())
    said = _("Agents moved to {{model}}: {{count}}.", {"model": to, "count": len(done)})
    if left:
        said += " " + _("Left alone: {{count}}.", {"count": left})
    return await page(said, undo="models/undo" if done else "", was=done)


def _which_replacement(_, offered: list[str]) -> dict:
    """Both parts are picked, never typed: a name nobody offers cannot be sent."""
    now = AGENT_REPLACEMENT.fresh()
    return {
        "kind": "replacement",
        "return": "agents-models-name",
        "title": _("When a model is gone, its agents move to"),
        "note": _(
            "An agent moves by itself once its model has been missing for 24 hours. It keeps everything else, and its card says so."
        ),
        "action": "models/name",
        "selects": [
            {
                "name": "to",
                "label": _("Model"),
                "options": [
                    {"value": "", "label": _("None: nothing moves")},
                    *({"value": name, "label": name} for name in offered),
                ],
                "value": now.get("model") or "",
            },
            {
                "name": "effort",
                "label": _("How hard it thinks"),
                "options": [
                    {"value": level, "label": level or _("The model decides")}
                    for level in get_args(gone_models.Effort)
                ],
                "value": now.get("reasoning_effort") or "",
            },
        ],
        "settled": {"sure": "1"},
        "submit": _("Save"),
        "cancel": _("Cancel"),
    }


def _move_now(_, watch, plan) -> dict:
    """How many would move, and how many would not and why. A count sits after its
    words, so no sentence has to agree with a number."""
    to = {"model": watch.to}
    facts = [_("Agents that move: {{count}}", {"count": len(plan.move)})]
    if plan.unseen:
        facts.append(
            _(
                "Of these, with a model no check ever saw, so it may have been on a connection that is gone: {{count}}",
                {"count": plan.unseen},
            )
        )
    for why, count in plan.stay.most_common():
        facts.append(
            _("Stay: {{count}}. {{reason}}", {"count": count, "reason": _(why)})
        )
    unsure = {
        "vision": "Nobody knows whether {{model}} takes pictures. Agents that do: {{count}}",
        "tools": "Nobody knows whether {{model}} takes tools. Agents that use some: {{count}}",
    }
    for ability, count in plan.not_known.items():
        facts.append(_(unsure[ability], {**to, "count": count}))
    return {
        "kind": "models",
        "return": "agents-models-move",
        "title": _("Move agents to {{model}} now?", to)
        if watch.to
        else _("No replacement is named."),
        "note": _("Each keeps everything else, and the name of its old model."),
        "facts": facts,
        "action": "models/move",
        "settled": {"to": watch.to, "sure": "1"},
        "submit": _("Move them") if plan.move else "",
        "cancel": _("Cancel"),
    }


def _admins_only(user) -> None:
    from sage_is_ai.constants import ERROR_MESSAGES

    if user.role != "admin":
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, ERROR_MESSAGES.ACCESS_PROHIBITED
        )


def _pick(models, agent_id: str):
    for model in models:
        if model.id == agent_id:
            return model
    raise HTTPException(status.HTTP_404_NOT_FOUND, "No such agent")


async def _find(user, agent_id: str):
    """One agent, through the same visibility filter as the list."""
    return _pick(await _visible(user), agent_id)


async def export_agents(user, agent_id: str = "") -> list[dict]:
    """One agent, or all of them, as the JSON the import side reads.

    The browser used to assemble this with `file-saver` from a list it already
    held. The server has the data, so the download is a link — which is the only
    reason `file-saver` was a dependency of this surface.

    NOTE, and this is load-bearing for the avatar work: the export carries
    `meta.profile_image_url` verbatim, so today it is self-contained and imports
    into any instance. If avatars ever move out of the row and into storage, this
    is the function that has to re-inline them, or every export silently becomes
    non-portable and nobody finds out until someone imports one elsewhere.
    """
    models = [await _find(user, agent_id)] if agent_id else await _visible(user)
    return [m.model_dump(exclude={"user"}) for m in models]


# All that a shared file holds of an agent's `params` and `meta`. A list of what goes,
# so a field nobody thought of stays here: custom parameters can hold a key, knowledge
# and tools name things of this box, tags name its folders, `embed` its websites.
_SHARED_PARAMS = (
    "system", "temperature", "top_p", "top_k", "min_p", "max_tokens", "num_ctx",
    "frequency_penalty", "presence_penalty", "repeat_penalty", "seed", "stop",
    "reasoning_effort", "think", "function_calling", "stream_response", "format",
)  # fmt: skip
_SHARED_META = ("description", "profile_image_url", "capabilities", "suggestion_prompts")


async def share_agent(user, agent_id: str) -> list[dict]:
    """One agent to hand to somebody, in the shape the import reads. `export_agents` is
    the whole agent, for this box; this is the part that may travel.

    It comes in private, and under an id of its own, so it is never open to everyone
    there and never writes over an agent of theirs."""
    agent = await _find(user, agent_id)

    def kept(held, names):
        held = held.model_dump()
        return {name: held[name] for name in names if held.get(name) is not None}

    meta = kept(agent.meta, _SHARED_META)
    if not meta.get("profile_image_url", "").startswith(_DATA_PREFIX):
        meta.pop("profile_image_url", None)  # an address on this box means nothing elsewhere
    return [
        {
            "id": f"{agent.id}-{secrets.token_hex(3)}",
            "name": agent.name,
            "base_model_id": agent.base_model_id,
            "params": kept(agent.params, _SHARED_PARAMS),
            "meta": meta,
            "access_control": {},
        }
    ]


async def import_agents(request: Request, user, payload: bytes) -> str:
    """Create or update agents from an exported file, then re-render.

    Mirrors what the Svelte reader did in the browser, minus the part where it
    swallowed every error: its `.catch(() => null)` per row meant a file of
    twenty agents could import none of them and report nothing. This counts, and
    says how many landed and how many did not.
    """
    import json

    from sage_is_ai.models.models import ModelForm
    from sage_is_ai.routers.models import create_new_model, update_model_by_id

    _ = translator(request)
    try:
        rows = json.loads(payload or b"[]")
    except ValueError:
        return await render_agents(
            request, user, message=_("That file is not valid JSON.")
        )
    if not isinstance(rows, list):
        return await render_agents(
            request, user, message=_("That file is not valid JSON.")
        )

    done, failed = 0, 0
    existing = {m.id for m in await _visible(user)}
    for row in rows:
        # An export from the model editor nests the agent under `info`; one from
        # this page does not. Both shapes are accepted, because a person with a
        # file does not know which tool made it.
        data = (
            row.get("info")
            if isinstance(row, dict) and isinstance(row.get("info"), dict)
            else row
        )
        try:
            form = ModelForm(**data)
            if form.id in existing:
                await update_model_by_id(
                    request=request, id=form.id, form_data=form, user=user
                )
            else:
                await create_new_model(request=request, form_data=form, user=user)
            done += 1
        except (HTTPException, TypeError, ValueError):
            failed += 1

    message = _("Imported {{count}} agents.", {"count": done})
    if failed:
        message += " " + _("{{count}} could not be read.", {"count": failed})
    return await render_agents(request, user, message=message)


async def avatar_bytes(user, agent_id: str) -> tuple[bytes, str]:
    """One agent's stored picture, decoded.

    Reached through the same visibility filter as the list rather than by a
    direct table lookup, so a reader cannot fetch the avatar of an agent they
    cannot see by guessing an id. A 404 for both "no such agent" and "not yours",
    because telling them apart tells an outsider which ids exist.
    """
    listed = await _visible(user)
    for model in [*listed, *_chat_only(user, listed)]:
        if model.id == agent_id:
            return _decode(
                (getattr(model, "meta", None) and model.meta.profile_image_url) or ""
            )
    raise HTTPException(status.HTTP_404_NOT_FOUND, "No image")
