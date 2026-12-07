"""Sites: the websites that may show this box's chat (docs/contracts/embed.md).

An admin adds a site, names the origins its pages are served from and the
agents it may use, and gets its secret once. Plain HTML first: the page ships
unstyled until it is reviewed.
"""

from __future__ import annotations

from fastapi import Request

from sage_is_ai.models.embed import EmbedReceipts, EmbedTickets
from sage_is_ai.models.models import Models
from sage_is_ai.models.sites import Sites
from sage_is_ai.pages.templates import render
from sage_is_ai.utils import embed

__all__ = ["render_sites", "add_site", "save_site", "rotate_site"]

BASE = "/pages/admin/sites"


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


def _fields(form) -> dict:
    return {
        "name": form.get("name") or "",
        "origins": _lines(form.get("origins")),
        "agents": form.getlist("agents"),
        "transcripts": form.getlist("transcripts"),
        "daily_cap": int(form.get("daily_cap") or 0) if str(form.get("daily_cap") or "0").isdigit() else 0,
        "sink_url": form.get("sink_url") or "",
        # Blank keeps the secret already set: the page never shows it back.
        "sink_secret": form.get("sink_secret") or "",
    }


def _snippet(box: str, site_id: str, agent: dict) -> str:
    """The script tag, then one button per form the agent has: a site copies what it wants."""
    lines = [f'<script src="{box}/embed/v1/loader.js" data-site="{site_id}" data-agent="{agent["id"]}" defer></script>']
    for name in agent["forms"]:
        label = "Contact us" if name == "contact" else name.replace("_", " ").capitalize()
        lines.append(f'<button type="button" data-sage-form="{name}">{label}</button>')
    return "\n".join(lines)


def render_sites(request: Request, *, message: str = "", secret: str = "", secret_for: str = "") -> str:
    box = str(request.base_url).rstrip("/")
    rows = []
    for site in Sites.all():
        public = [agent for agent in embed_agents() if agent["id"] in site.agents and agent["kind"] == "public"]
        rows.append(
            {
                "site": site,
                "origins": "\n".join(site.origins),
                "spent": EmbedReceipts.spent(site.id),
                "receipts": EmbedReceipts.recent(site.id, 5),
                # The snippet is only useful for an agent a visitor may start by themselves.
                "snippet": _snippet(box, site.id, public[0]) if public else "",
            }
        )
    return render(
        "sites.html", base=BASE, rows=rows, agents=embed_agents(), modes=embed.TRANSCRIPTS,
        message=message, secret=secret, secret_for=secret_for,
    )


async def add_site(request: Request, form) -> str:
    site_id = str(form.get("id") or "").strip().lower()
    try:
        site, secret = Sites.create(site_id, _fields(form))
    except (embed.Refused, ValueError) as error:
        return render_sites(request, message=f"Not added: {getattr(error, 'detail', error)}")
    return render_sites(request, message=f"Added {site.id}. Copy its secret now; it is not shown again.", secret=secret, secret_for=site.id)


async def save_site(request: Request, site_id: str, form) -> str:
    if Sites.get(site_id) is None:
        return render_sites(request, message="No such site.")
    try:
        Sites.update(site_id, {**_fields(form), "is_active": form.get("is_active") == "on"})
    except (embed.Refused, ValueError) as error:
        return render_sites(request, message=f"Not saved: {getattr(error, 'detail', error)}")
    if form.get("is_active") != "on":
        EmbedTickets.revoke_site(site_id)  # a switched-off site's open chats stop at once
    return render_sites(request, message=f"Saved {site_id}.")


async def rotate_site(request: Request, site_id: str) -> str:
    secret = Sites.rotate(site_id)
    if secret is None:
        return render_sites(request, message="No such site.")
    return render_sites(request, message=f"New secret for {site_id}. The old one no longer works. Copy it now; it is not shown again.", secret=secret, secret_for=site_id)
