"""Sites: the websites that can show a Sage.is AI chat (docs/contracts/embed.md).

An admin adds a site, names the origins its pages are served from and the
agents it may use, and gets its secret once. Plain HTML first: the page ships
unstyled until it is reviewed.
"""

from __future__ import annotations

import calendar
import time
import urllib.request

from fastapi import Request
from fastapi.concurrency import run_in_threadpool

from sage_is_ai.models.embed import EmbedReceipts, EmbedTickets
from sage_is_ai.models.models import Models
from sage_is_ai.models.sites import Sites, needs_proof, public_refusal
from sage_is_ai.pages.templates import render
from sage_is_ai.utils import embed

__all__ = ["render_sites", "render_site", "add_site", "save_site", "switch_site", "rotate_site", "delete_site",
           "prove_site"]

PROOF_PATH = "/.well-known/sage-embed.txt"

BASE = "/pages/admin/sites"

RECEIPT_DAYS = 30


def embed_agents() -> list[dict]:
    """Every agent an admin has switched on for other sites."""
    found = []
    for agent in Models.get_all_models():
        settings = agent.meta.model_dump().get("embed") or {}
        if settings.get("enabled"):
            found.append({"id": agent.id, "name": agent.name, "kind": settings.get("kind") or "team",
                          "forms": sorted(embed.forms_of(settings))})
    return sorted(found, key=lambda row: row["name"].lower())


def _lines(text) -> list[str]:
    return [line.strip() for line in str(text or "").replace(",", "\n").splitlines() if line.strip()]


# Who may keep a copy of a site's chats. A site can run chats that need different keepers,
# so it allows a set and each ticket picks one of them (routers/embed.py).
KEEPERS = ("none", "host", "aiui")


def _fields(form) -> dict:
    keepers = [mode for mode in form.getlist("transcripts") if mode in KEEPERS]
    if not keepers:
        raise ValueError("tick at least one choice for who may keep a copy of each chat")
    return {
        "name": form.get("name") or "",
        "origins": _lines(form.get("origins")),
        "agents": form.getlist("agents"),
        "transcripts": keepers,
        "daily_cap": int(form.get("daily_cap") or 0) if str(form.get("daily_cap") or "0").isdigit() else 0,
        "sink_url": form.get("sink_url") or "",
        # Blank keeps the secret already set: the page never shows it back.
        "sink_secret": form.get("sink_secret") or "",
        "terms": form.get("terms") == "on",
    }


def _snippet(box: str, site_id: str, agent: dict) -> str:
    """The script tag, then one button per form the agent has: a site copies what it wants.

    The tag names the loader by its version and carries its integrity value, so a
    changed file fails closed on the site's page. A new loader means a new snippet.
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


def render_sites(request: Request, *, message: str = "") -> str:
    """Every site in one table; adding one opens a short dialog."""
    from sage_is_ai import env

    box = str(request.base_url).rstrip("/")
    agents = embed_agents()
    return render(
        "sites.html", base=BASE, rows=[_row(box, site, agents) for site in Sites.all()], agents=agents,
        keepers=KEEPERS, message=message, no_public_model=not env.EMBED_PUBLIC_MODELS,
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
        calls = [(time.strftime("%Y-%m-%d %H:%M", time.gmtime(row.created_at or 0)), row) for row in found]
    return render(
        "site.html", base=BASE, row=_row(str(request.base_url).rstrip("/"), site, agents), site=site,
        agents=agents, keepers=KEEPERS, tab=tab, tabs=TABS, message=message, secret=secret,
        days=days, receipts=calls, day=day if bounds else "", receipt_days=RECEIPT_DAYS,
        no_public_model=not env.EMBED_PUBLIC_MODELS,
    )


async def add_site(request: Request, form) -> str:
    site_id = str(form.get("id") or "").strip().lower()
    try:
        site, secret = Sites.create(site_id, _fields(form))
    except (embed.Refused, ValueError) as error:
        return render_sites(request, message=f"Not added: {getattr(error, 'detail', error)}")
    return render_site(request, site.id, message=f"Added {site.id}. Copy its secret now. You won't see it again.", secret=secret)


async def save_site(request: Request, site_id: str, form) -> str:
    if Sites.get(site_id) is None:
        return render_sites(request, message="No such site.")
    try:
        Sites.update(site_id, _fields(form))  # on and off is its own action: switch_site
    except (embed.Refused, ValueError) as error:
        return render_site(request, site_id, message=f"Not saved: {getattr(error, 'detail', error)}")
    return render_site(request, site_id, message=f"Saved {site_id}.")


def _confirmed(form, site_id: str) -> bool:
    """A risky action names its site: the admin types the id, and the server checks it too."""
    return str(form.get("confirm") or "").strip() == site_id


async def switch_site(request: Request, site_id: str, form) -> str:
    """Switch a site on, or off with its id typed in. Off ends its open chats at once."""
    if Sites.get(site_id) is None:
        return render_sites(request, message="No such site.")
    on = form.get("on") == "1"
    if not on and not _confirmed(form, site_id):
        return render_site(request, site_id, message=f"Not switched off. Type {site_id} to confirm.")
    Sites.update(site_id, {"is_active": on})
    if not on:
        EmbedTickets.revoke_site(site_id)
    return render_site(request, site_id, message=f"{site_id} is switched {'on' if on else 'off'}.")


async def delete_site(request: Request, site_id: str, form) -> str:
    """Remove a site with its id typed in. Its chats end and its secret stops; its receipts stay."""
    if Sites.get(site_id) is None:
        return render_sites(request, message="No such site.")
    if not _confirmed(form, site_id):
        return render_site(request, site_id, message=f"Not deleted. Type {site_id} to confirm.")
    EmbedTickets.revoke_site(site_id)
    Sites.delete(site_id)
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


async def prove_site(request: Request, site_id: str) -> str:
    site = Sites.get(site_id)
    if site is None:
        return render_sites(request, message="No such site.")
    token = Sites.proof_for(site_id)
    missing = [origin for origin in needs_proof(site) if await run_in_threadpool(fetch_proof, origin) != token]
    if missing:
        return render_site(request, site_id, tab="install",
                           message=f"Not verified. The file at {PROOF_PATH} is missing or wrong on {', '.join(missing)}.")
    Sites.proven(site_id)
    return render_site(request, site_id, tab="install", message=f"Domain verified for {site_id}.")


async def rotate_site(request: Request, site_id: str, form) -> str:
    if Sites.get(site_id) is None:
        return render_sites(request, message="No such site.")
    if not _confirmed(form, site_id):
        return render_site(request, site_id, message=f"No new secret made. Type {site_id} to confirm.")
    secret = Sites.rotate(site_id)
    if secret is None:
        return render_sites(request, message="No such site.")
    return render_site(request, site_id, message=f"New secret for {site_id}. The old one has stopped working. Copy this one now. You won't see it again.", secret=secret)
