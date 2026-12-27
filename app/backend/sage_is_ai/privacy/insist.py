"""A caller who insists on the filter (docs/privacy.md, "Insisting on the filter").

A chat call's `privacy` field takes `known`, `require` and `memory`. With
`require`, every model call made for that request runs the filter or does not
happen. Local is no exception: "local" is an admin's setting, and for Ollama a
guess, so nothing here knows that the text stays on the box.

A refusal is kept on the request. The chat path swallows the errors of its side
tasks, and the answer must not go out as if one had not been refused.
"""

from __future__ import annotations

import json

from fastapi import HTTPException, Request

from sage_is_ai.privacy import hooks
from sage_is_ai.sprigs.embedding_dispatch import SPRIG_API_KEY

KEYS = ("known", "require", "memory")


class Refused(HTTPException):
    """409, as the embedded chat answers when its agent needs the filter."""

    def __init__(self, why: str):
        super().__init__(status_code=409, detail=f"This call requires the privacy filter: {why}")


def read(request, field) -> None:
    """Check a chat call's `privacy` field and note on the request what it asks.
    `known` alone changes nothing. A key or a value that cannot be read is
    refused, since a typo would otherwise drop the protection in silence."""
    if not field:
        return
    if not isinstance(field, dict):
        raise HTTPException(status_code=400, detail="privacy must be an object")
    unknown = sorted(set(field) - set(KEYS))
    if unknown:
        raise HTTPException(
            status_code=400, detail=f"privacy takes {', '.join(KEYS)}, not {', '.join(unknown)}"
        )
    if "require" not in field and "memory" not in field:
        return
    for key in ("require", "memory"):
        if not isinstance(field.get(key, False), bool):
            raise HTTPException(status_code=400, detail=f"privacy.{key} must be true or false")
    known = field.get("known", [])
    if not isinstance(known, list) or not all(map(_usable, known)):
        raise HTTPException(
            status_code=400,
            detail='privacy.known must be a list of {"kind", "value"}, each value two characters or more',
        )
    request.state.privacy_asked = field
    if field.get("memory"):
        request.state.privacy_memory = True


def _usable(hint) -> bool:
    """What `hint_rules` acts on; it skips the rest without a word."""
    return (
        isinstance(hint, dict)
        and isinstance(hint.get("kind", ""), str)
        and isinstance(hint.get("value"), str)
        and len(hint["value"].strip()) >= 2
    )


def required(request) -> bool:
    return hooks.asked(request).get("require") is True


def stop(request, why: str) -> None:
    """Refuse the whole request when its caller insists; otherwise nothing."""
    if required(request):
        request.state.privacy_refused = why
        raise Refused(why) from None


def cover(request, model: dict) -> None:
    """Refuse a model the filter would not run on, and any call after a refusal."""
    if not required(request):
        return
    earlier = getattr(request.state, "privacy_refused", None)
    if earlier:
        stop(request, earlier)
    if model.get("pipe"):
        stop(request, f"{model.get('id')} is a pipe function, which is handed more than the filter reads")
    # An arena picks a model whose own call comes back here; a direct one never does.
    arena = model.get("owned_by") == "arena" and not getattr(request.state, "direct", False)
    if not arena and not hooks.active_for(request, model):
        stop(request, f"it is off for {model.get('id')}. An admin can turn it on, for a local connection too")


def embedding(request):
    """The embedding function, which no filter covers: refused off the box."""
    cfg = request.app.state.config
    _on_box(request, "embedding", cfg.RAG_EMBEDDING_ENGINE, cfg.RAG_OPENAI_API_BASE_URL, cfg.RAG_OPENAI_API_KEY)
    return request.app.state.EMBEDDING_FUNCTION


def reranking(request):
    cfg = request.app.state.config
    _on_box(request, "reranking", cfg.RAG_RERANKING_ENGINE, cfg.RAG_EXTERNAL_RERANKER_URL, cfg.RAG_EXTERNAL_RERANKER_API_KEY)
    return request.app.state.RERANKING_FUNCTION


def _on_box(request, what: str, engine, url, key) -> None:
    """In this process, or in a Sprig this box started. That much the code knows."""
    sprig = engine in ("openai", "external") and key == SPRIG_API_KEY and str(url).startswith("http://127.0.0.1:")
    if engine not in ("", None, "chroma") and not sprig:
        stop(request, f"the {what} engine is outside this box, and the filter does not cover it")


async def refuse_here(request: Request) -> None:
    """A dependency for routes the filter never sees: a call that asks for more
    than `known` is refused, not sent on with its wish ignored."""
    if request.headers.get("content-type", "").lower().startswith("multipart/"):
        return
    body = await request.body()
    if b'"privacy"' not in body:
        return
    try:
        field = json.loads(body).get("privacy")
    except (ValueError, AttributeError):
        return  # not a JSON object: the route's own error
    if field and not (isinstance(field, dict) and set(field) == {"known"}):
        raise Refused("this route does not run it. Use /api/chat/completions")
