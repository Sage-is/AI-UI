"""Sites: the websites that may show this box's chat (docs/contracts/embed.md).

An admin adds a site, names the origins its pages are served from and the
agents it may use, and gets its secret once. Plain HTML first: the page ships
unstyled until it is reviewed.
"""

from __future__ import annotations

import time
import urllib.request

from fastapi import Request
from fastapi.concurrency import run_in_threadpool

from sage_is_ai.models.embed import EmbedReceipts, EmbedTickets
from sage_is_ai.models.models import Models
from sage_is_ai.models.sites import Sites, needs_proof, public_refusal
from sage_is_ai.pages.templates import render
from sage_is_ai.utils import embed

__all__ = ["render_sites", "add_site", "save_site", "rotate_site", "prove_site", "render_receipts"]

PROOF_PATH = "/.well-known/sage-embed.txt"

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


def render_sites(request: Request, *, message: str = "", secret: str = "", secret_for: str = "") -> str:
    from sage_is_ai import env

    box = str(request.base_url).rstrip("/")
    rows = []
    for site in Sites.all():
        public = [agent for agent in embed_agents() if agent["id"] in site.agents and agent["kind"] == "public"]
        spent = EmbedReceipts.spent(site.id)
        rows.append(
            {
                "site": site,
                "origins": "\n".join(site.origins),
                "spent": spent,
                # Alarms at half and four fifths of the day's cap.
                "share": (100 * spent // site.daily_cap) if site.daily_cap else 0,
                "to_prove": needs_proof(site),
                "proof": Sites.proof_for(site.id) if needs_proof(site) else "",
                "proof_path": PROOF_PATH,
                "public_refusal": public_refusal(site) if public else None,
                "receipts": EmbedReceipts.recent(site.id, 5),
                # The snippet is only useful for an agent a visitor may start by themselves.
                "snippet": _snippet(box, site.id, public[0]) if public else "",
            }
        )
    return render(
        "sites.html", base=BASE, rows=rows, agents=embed_agents(), modes=embed.TRANSCRIPTS,
        message=message, secret=secret, secret_for=secret_for, no_public_model=not env.EMBED_PUBLIC_MODELS,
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


def render_receipts(site_id: str) -> str:
    """One site's spend: credits per day for two weeks, then its last hundred calls."""
    site = Sites.get(site_id)
    if site is None:
        return render("site-receipts.html", base=BASE, site=None, days=[], receipts=[])
    calls = [(time.strftime("%Y-%m-%d %H:%M", time.gmtime(row.created_at or 0)), row)
             for row in EmbedReceipts.recent(site_id, 100)]
    return render("site-receipts.html", base=BASE, site=site, days=EmbedReceipts.by_day(site_id), receipts=calls)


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
        return render_sites(request, message=f"Not proven: {', '.join(missing)} did not show the proof at {PROOF_PATH}.")
    Sites.proven(site_id)
    return render_sites(request, message=f"Proven: {site_id} holds its domains.")


async def rotate_site(request: Request, site_id: str) -> str:
    secret = Sites.rotate(site_id)
    if secret is None:
        return render_sites(request, message="No such site.")
    return render_sites(request, message=f"New secret for {site_id}. The old one no longer works. Copy it now; it is not shown again.", secret=secret, secret_for=site_id)
