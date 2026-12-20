"""One agent's settings for other sites, and its prompt (docs/contracts/embed.md).

The prompt is the agent's own `params.system`: the same text its chats in this
box use. The embed settings live in `meta.embed`, which needs no migration.
Plain HTML first: the page ships unstyled until it is reviewed.
"""

from __future__ import annotations

from fastapi import Request

from sage_is_ai.models.models import ModelForm, Models
from sage_is_ai.models.sites import Sites
from sage_is_ai.pages.templates import render
from sage_is_ai.utils import embed

__all__ = ["render_agent_embed", "save_agent_embed"]

BASE = "/pages/admin/agent-embed"


def _number(value, default, low, high, kind=int):
    try:
        return max(low, min(high, kind(value)))
    except (TypeError, ValueError):
        return default


def render_agent_embed(request: Request, agent_id: str, *, message: str = "") -> str:
    agent = Models.get_model_by_id(agent_id)
    if agent is None:
        return render("agent-embed.html", base=BASE, agent=None, message="No such agent.")
    settings = {
        "enabled": False, "kind": "team", "display_name": "", "up_front_title": "", "greeting": "", "transcript": "host",
        "max_tokens": 1024, "credit_multiplier": 1, "require_filter": True, "ask_mode": "never", "page_aware": True,
        **(agent.meta.model_dump().get("embed") or {}),
    }
    contact = embed.forms_of(settings).get("contact")
    return render(
        "agent-embed.html", base=BASE, agent=agent, settings=settings,
        system=agent.params.model_dump().get("system") or "",
        kinds=embed.KINDS, modes=embed.TRANSCRIPTS, ask_modes=embed.ASK_MODES, up_front_default=embed.UP_FRONT_TITLE,
        contact=contact, contact_fields=embed.CONTACT_FIELDS,
        asked={field["name"] for field in (contact or {}).get("fields", [])} or {"name", "email", "message"},
        sites=[site.id for site in Sites.all() if agent.id in site.agents],
        message=message,
    )


async def save_agent_embed(request: Request, form) -> str:
    agent_id = str(form.get("id") or "")
    agent = Models.get_model_by_id(agent_id)
    if agent is None:
        return render_agent_embed(request, agent_id)
    meta = agent.meta.model_dump()
    kept = meta.get("embed") or {}
    forms = {name: form for name, form in (kept.get("forms") or {}).items() if name != "contact"}
    if form.get("contact") == "on":
        # The page's one form. Any other form an import brought in stays as it was.
        chosen = set(form.getlist("contact_fields")) | {"email"}
        forms["contact"] = {
            "title": str(form.get("contact_title") or "Contact us").strip()[:120],
            "fields": [field for field in embed.CONTACT_FIELDS if field["name"] in chosen],
            "consent": {"text": str(form.get("consent") or "").strip()[:1000]},
            "privacy_url": str(form.get("privacy_url") or "").strip()[:500],
            "submit_label": "Send",
            "thanks": str(form.get("thanks") or "").strip()[:500] or "Thank you. We will be in touch.",
        }
    if form.get("kind") == "public":
        # Anyone may meet a public agent, so each of its forms says what the details are for.
        bare = sorted(name for name, shown in embed.forms_of({"forms": forms}).items() if not shown["consent"]["text"])
        if bare:
            return render_agent_embed(
                request, agent.id,
                message=f"Not saved: a public agent's form needs a consent line. Write one for the {bare[0]} form.")
    meta["embed"] = {
        **kept,  # other keys this page does not draw stay as they are
        "forms": forms,
        "ask_mode": form.get("ask_mode") if form.get("ask_mode") in embed.ASK_MODES else "never",
        "enabled": form.get("enabled") == "on",
        "kind": form.get("kind") if form.get("kind") in embed.KINDS else "team",
        "display_name": embed.one_line(form.get("display_name"), ""),
        "up_front_title": embed.one_line(form.get("up_front_title"), ""),
        "greeting": str(form.get("greeting") or "").strip()[:500],
        "transcript": form.get("transcript") if form.get("transcript") in embed.TRANSCRIPTS else "host",
        "max_tokens": _number(form.get("max_tokens"), 1024, 64, 4096),
        "credit_multiplier": _number(form.get("credit_multiplier"), 1, 0, 100, float),
        "require_filter": form.get("require_filter") == "on",
        "page_aware": form.get("page_aware") == "on",
    }
    params = agent.params.model_dump()
    params["system"] = str(form.get("system") or "")
    saved = Models.update_model_by_id(
        agent.id,
        ModelForm(
            id=agent.id, base_model_id=agent.base_model_id, name=agent.name,
            meta=meta, params=params, access_control=agent.access_control, is_active=agent.is_active,
        ),
    )
    return render_agent_embed(request, agent.id, message="Saved." if saved else "Not saved.")
