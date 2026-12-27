"""Sites: the websites that can show a Sage.is AI chat (docs/contracts/embed.md).

An admin adds a site, names the origins its pages are served from and the
agents it may use, and gets its secret once. An admin may also make a key for a
program that does the same through routers/embed_sites.py. What a site may hold
is checked in models/sites.py, for both.
"""

from __future__ import annotations

import calendar
import time
import urllib.request

from fastapi import Request
from fastapi.concurrency import run_in_threadpool

from sage_is_ai.models.embed import EmbedReceipts, EmbedTickets
from sage_is_ai.models.models import Models
from sage_is_ai.models.sites import (
    DEFAULT_DAILY_CAP, DEFAULT_TRANSCRIPTS, SERVER, By, SiteChanges, SiteKeys, Sites, embed_agents, needs_proof, public_refusal,
)
from sage_is_ai.pages.templates import render
from sage_is_ai.utils import embed

__all__ = ["render_sites", "render_site", "add_site", "save_site", "switch_site", "rotate_site", "delete_site",
           "prove_site", "add_key", "change_key", "end_key"]

PROOF_PATH = "/.well-known/sage-embed.txt"

BASE = "/pages/admin/sites"

RECEIPT_DAYS = 30
CHANGES_SHOWN = 20


def _lines(text) -> list[str]:
    return [line.strip() for line in str(text or "").replace(",", "\n").splitlines() if line.strip()]


# Who may keep a copy of a site's chats. A site can run chats that need different keepers,
# so it allows a set and each ticket picks one of them (routers/embed.py).
KEEPERS = ("none", "host", "aiui")


def _number(value):
    """A number typed in a form. Words and a blank stay as they are, to be refused, never read as 0."""
    text = str(value or "").strip()
    return int(text) if text.isdecimal() else text


def _fields(form) -> dict:
    """The Settings form as `Sites` takes it; `Sites` does the checking."""
    return {
        "name": form.get("name") or "",
        "origins": _lines(form.get("origins")),
        "agents": form.getlist("agents"),
        "transcripts": form.getlist("transcripts"),
        "daily_cap": _number(form.get("daily_cap")),
        "sink_url": form.get("sink_url") or "",
        # Blank keeps the secret already set: the page never shows it back.
        **({"sink_secret": form.get("sink_secret")} if form.get("sink_secret") else {}),
        "terms": form.get("terms") == "on",
        "programs_may_change": form.get("programs_may_change") == "on",
    }


def _by(user) -> By:
    """The signed-in person, as the record names them."""
    return By(f"user:{user.id}", user.name) if user else SERVER


def _snippet(box: str, site_id: str, agent: dict) -> str:
    """The script tag, then one button per form the agent has: a site copies what it wants.

    The tag names the loader by its version and carries its integrity value, so a
    changed file fails closed on the site's page. A release with a new loader goes on
    serving the old ones, so a snippet pasted before it keeps its chat.
    """
    from sage_is_ai.routers.embed import loader_version

    version, integrity = loader_version()
    lines = [embed.loader_tag(f"{box}/embed/v1/loader-{version}.js", site_id, agent["id"],
                              {"integrity": integrity, "crossorigin": "anonymous"})]
    for name in agent["forms"]:
        label = "Contact us" if name == "contact" else name.replace("_", " ").capitalize()
        lines.append(f'<button type="button" data-sage-form="{name}">{label}</button>')
    return "\n".join(lines)


TABS = ("settings", "install", "receipts")


def _row(box: str, site, agents: list[dict]) -> dict:
    """One site as the list and its own page show it, with what its public chat still needs."""
    from sage_is_ai import env

    public = [agent for agent in agents if agent["id"] in site.agents and agent["kind"] == "public"]
    spent = EmbedReceipts.spent(site.id)
    names = [agent["name"] for agent in agents if agent["id"] in site.agents]
    # In the order an admin does them; the Install tab numbers them. A team-only site
    # needs no more than the first two: the public rules bind a chat a visitor starts.
    steps = [
        {"key": "on", "label": "Switched on", "done": bool(site.is_active)},
        {"key": "agent", "label": "An agent chosen", "done": bool(names)},
    ]
    if public:
        steps += [
            {"key": "model", "label": "A public model set in Sage.is AI", "done": bool(env.EMBED_PUBLIC_MODELS)},
            {"key": "terms", "label": "Terms accepted", "done": bool(site.terms_at)},
            {"key": "proof", "label": "Domain verified", "done": bool(site.proven_at) or not needs_proof(site)},
        ]
    left = [step["label"] for step in steps if not step["done"]]
    status = "Off" if not site.is_active else "Ready" if not left else f"{len(left)} step{'s' if len(left) > 1 else ''} left"
    return {
        "site": site,
        "origins": "\n".join(site.origins),
        "agent_names": names,
        "spent": spent,
        # Alarms at half and four fifths of the day's cap.
        "share": (100 * spent // site.daily_cap) if site.daily_cap else 0,
        "steps": steps,
        "left": left,
        "status": status,
        "to_prove": needs_proof(site),
        "proof": Sites.proof_for(site.id) if needs_proof(site) else "",
        "proof_path": PROOF_PATH,
        "public_refusal": public_refusal(site) if public else None,
        # The snippet is only useful for an agent a visitor may start by themselves.
        "snippet": _snippet(box, site.id, public[0]) if public else "",
    }


def _when(at) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.gmtime(at or 0))


ACTIONS = {"added": "added", "changed": "changed", "secret": "made a new secret for", "deleted": "deleted"}
LABELS = {
    "name": "Name", "origins": "Web addresses", "agents": "Agents", "transcripts": "Who may keep a copy",
    "daily_cap": "Daily credit limit", "is_active": "Switched on", "sink_url": "CRM intake URL",
    "sink_secret": "Shared secret", "programs_may_change": "Programs may change it", "terms_at": "Terms accepted", "proven_at": "Domain verified",
}


KEEPER_WORDS = {"none": "no one", "host": "the website", "aiui": "Sage.is AI"}


def _names() -> dict[str, str]:
    """Every agent's name by its id. An agent that is gone has none, and shows by its id."""
    return {agent.id: agent.name for agent in Models.get_all_models()}


def _plain(name: str, value, names: dict[str, str]) -> str:
    """A recorded value in words."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if name == "daily_cap":
        return f"{value:,}" if value else "no limit"
    if name == "transcripts":
        value = [KEEPER_WORDS.get(mode, mode) for mode in value]
    if name == "agents":
        value = [names.get(agent, agent) for agent in value]
    return ", ".join(value) or "none" if isinstance(value, list) else str(value or "none")


def _changes() -> list[dict]:
    """The latest changes to every site, each as one sentence and its new values."""
    names = _names()
    return [
        {"when": _when(row.at), "who": row.by_name, "key": row.by_id.startswith("key:"),
         "did": ACTIONS.get(row.action, row.action), "site": row.site_id,
         "fields": [f"{label}: {_plain(name, row.fields[name], names)}" for name, label in LABELS.items() if name in row.fields]}
        for row in SiteChanges.recent(CHANGES_SHOWN)
    ]


def _keys() -> list[dict]:
    """Each key with its limits and, from the record, the sites it added and changed."""
    names, done = _names(), SiteChanges.of_keys()
    return [{"key": key, "made": _when(key.created_at), "ended": _when(key.ended_at), "did": done.get(key.id),
             "agents": [names.get(agent, agent) for agent in key.agents]} for key in SiteKeys.all()]


def render_sites(request: Request, *, message: str = "", key_message: str = "", key_name: str = "",
                 secret: str = "", ended_now: bool = False) -> str:
    """Every site in one table, then the keys programs use and the latest changes. Adding a
    site opens a short dialog. What a key's form answers shows beside the keys, not at the
    top: the page swaps in place, and the top may be out of sight."""
    from sage_is_ai import env

    box = str(request.base_url).rstrip("/")
    agents = embed_agents()
    sites = Sites.all()
    return render(
        "sites.html", base=BASE, rows=[_row(box, site, agents) for site in sites], agents=agents,
        site_ids={site.id for site in sites}, default_cap=DEFAULT_DAILY_CAP, ended_now=ended_now,
        keepers=KEEPERS, new_keepers=DEFAULT_TRANSCRIPTS, message=message, no_public_model=not env.EMBED_PUBLIC_MODELS,
        keys=_keys(), key_message=key_message, key_name=key_name, secret=secret, changes=_changes(),
    )


def _day_bounds(day: str) -> tuple[int, int] | None:
    """A UTC day as written in the receipts table, as [start, end) seconds; None when it is not one."""
    try:
        start = calendar.timegm(time.strptime(day, "%Y-%m-%d"))
    except (TypeError, ValueError):
        return None
    return start, start + 86400


def render_site(request: Request, site_id: str, *, tab: str = "settings", day: str = "", message: str = "",
                secret: str = "") -> str:
    """One site's own page, in three tabs. A new secret shows here once, at the top."""
    from sage_is_ai import env

    site = Sites.get(site_id)
    if site is None:
        return render_sites(request, message="No such site.")
    tab = tab if tab in TABS else "settings"
    agents = embed_agents()
    days, calls, bounds = [], [], None
    if tab == "receipts":
        days = EmbedReceipts.by_day(site_id, RECEIPT_DAYS)
        bounds = _day_bounds(day)
        found = EmbedReceipts.recent(site_id, 500, *bounds) if bounds else EmbedReceipts.recent(site_id, 100)
        calls = [(_when(row.created_at), row) for row in found]
    return render(
        "site.html", base=BASE, row=_row(str(request.base_url).rstrip("/"), site, agents), site=site,
        agents=agents, keepers=KEEPERS, tab=tab, tabs=TABS, message=message, secret=secret,
        days=days, receipts=calls, day=day if bounds else "", receipt_days=RECEIPT_DAYS,
        no_public_model=not env.EMBED_PUBLIC_MODELS,
    )


async def add_site(request: Request, form, user=None) -> str:
    site_id = str(form.get("id") or "").strip().lower()
    try:
        site, secret = Sites.create(site_id, _fields(form), by=_by(user))
    except embed.Refused as error:
        return render_sites(request, message=f"Not added: {error.detail}.")
    return render_site(request, site.id, message=f"Added {site.id}. Copy its secret now. You won't see it again.", secret=secret)


async def save_site(request: Request, site_id: str, form, user=None) -> str:
    if Sites.get(site_id) is None:
        return render_sites(request, message="No such site.")
    try:
        Sites.update(site_id, _fields(form), by=_by(user))  # on and off is its own action: switch_site
    except embed.Refused as error:
        return render_site(request, site_id, message=f"Not saved: {error.detail}.")
    return render_site(request, site_id, message=f"Saved {site_id}.")


def _confirmed(form, site_id: str) -> bool:
    """A risky action names its site: the admin types the id, and the server checks it too."""
    return str(form.get("confirm") or "").strip() == site_id


async def switch_site(request: Request, site_id: str, form, user=None) -> str:
    """Switch a site on, or off with its id typed in. Off ends its open chats at once."""
    if Sites.get(site_id) is None:
        return render_sites(request, message="No such site.")
    on = form.get("on") == "1"
    if not on and not _confirmed(form, site_id):
        return render_site(request, site_id, message=f"Not switched off. Type {site_id} to confirm.")
    Sites.update(site_id, {"is_active": on}, by=_by(user))
    return render_site(request, site_id, message=f"{site_id} is switched {'on' if on else 'off'}.")


async def delete_site(request: Request, site_id: str, form, user=None) -> str:
    """Remove a site with its id typed in. Its chats end and its secret stops; its receipts stay."""
    if Sites.get(site_id) is None:
        return render_sites(request, message="No such site.")
    if not _confirmed(form, site_id):
        return render_site(request, site_id, message=f"Not deleted. Type {site_id} to confirm.")
    EmbedTickets.revoke_site(site_id)
    Sites.delete(site_id, by=_by(user))
    return render_sites(request, message=f"Deleted {site_id}. Its receipts are kept.")


def fetch_proof(origin: str) -> str:
    """What the origin's proof file holds, or "" when it cannot be read."""
    if not embed.page_origin(origin):
        return ""
    try:
        sent = urllib.request.Request(origin + PROOF_PATH, headers={"User-Agent": "Sage.is AI site check"})
        with urllib.request.urlopen(sent, timeout=5) as answer:  # nosec B310 — http(s) only, checked above
            return answer.read(512).decode("utf-8", "replace").strip()
    except Exception:
        return ""


async def prove_site(request: Request, site_id: str, user=None) -> str:
    site = Sites.get(site_id)
    if site is None:
        return render_sites(request, message="No such site.")
    token = Sites.proof_for(site_id)
    missing = [origin for origin in needs_proof(site) if await run_in_threadpool(fetch_proof, origin) != token]
    if missing:
        return render_site(request, site_id, tab="install",
                           message=f"Not verified. The file at {PROOF_PATH} is missing or wrong on {', '.join(missing)}.")
    if not Sites.proven(site_id, site.origins, by=_by(user)):
        return render_site(request, site_id, tab="install",
                           message="Not verified. The site's web addresses changed during the check. Check again.")
    return render_site(request, site_id, tab="install", message=f"Domain verified for {site_id}.")


async def rotate_site(request: Request, site_id: str, form, user=None) -> str:
    if Sites.get(site_id) is None:
        return render_sites(request, message="No such site.")
    if not _confirmed(form, site_id):
        return render_site(request, site_id, message=f"No new secret made. Type {site_id} to confirm.")
    secret = Sites.rotate(site_id, by=_by(user))
    if secret is None:
        return render_sites(request, message="No such site.")
    return render_site(request, site_id, message=f"New secret for {site_id}. The old one has stopped working. Copy this one now. You won't see it again.", secret=secret)


async def add_key(request: Request, form, user=None) -> str:
    """A key for one program, with its limits. Its token shows on the page that answers, and never again."""
    try:
        key, token = SiteKeys.add(form.get("name"), _by(user), form.getlist("agents"), _number(form.get("max_daily_cap")))
    except embed.Refused as error:
        return render_sites(request, key_message=f"No key made: {error.detail}.")
    return render_sites(request, key_name=key.name, secret=token)


async def change_key(request: Request, key_id: str, form) -> str:
    """New limits for a key. The program keeps the key it has."""
    try:
        key = SiteKeys.change(key_id, form.getlist("agents"), _number(form.get("max_daily_cap")))
    except embed.Refused as error:
        return render_sites(request, key_message=f"Not changed: {error.detail}.")
    return render_sites(request, key_message=f"Saved {key.name}." if key else "No such key, or it has already ended.")


async def end_key(request: Request, key_id: str) -> str:
    key = SiteKeys.end(key_id)
    if key is None:
        return render_sites(request, key_message="No such key, or it has already ended.")
    return render_sites(request, key_message=f"{key.name} is ended. A program that still uses it is refused. "
                                             "Below is what it did. If someone stole it, make a new secret for each of "
                                             "those sites: they may still hold the old ones.", ended_now=True)
