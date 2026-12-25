"""The Sites API: an admin's own program sets up embedding sites (docs/api-server.md).

It does what a person does on the Sites page, through the same `Sites`, so the same
checks and the same record apply (models/sites.py). It has a key of its own, made
and ended on that page, which opens these five addresses and nothing else: no
AI-UI login, no ticket, no turn. A person's `sk-` key is refused here.

What needs a person stays with a person: accepting the terms, proving a domain,
and who may keep a copy of a chat. There is no delete.

Until an admin makes the first key, every address answers 404.
"""

import logging
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.exc import SQLAlchemyError

from sage_is_ai.models.sites import By, SiteKeys, SiteModel, Sites
from sage_is_ai.routers.embed import COULD_NOT, _client, _enabled, _refuse
from sage_is_ai.utils import embed
from sage_is_ai.utils.auth import bearer_security

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api/embed/v1/sites")

WRONG_KEYS = embed.Window(10, 60)  # per network: past it, nothing from there is tried for a minute
NO_KEY = "This needs a Sites key"  # the one answer to a missing, wrong or ended key
PERSON_ONLY = ("transcripts", "terms", "proven")


def _made(_on: None = Depends(_enabled)) -> None:
    if not SiteKeys.any():
        raise HTTPException(status_code=404)


def _program(request: Request, response: Response, _there: None = Depends(_made),
             auth: HTTPAuthorizationCredentials = Depends(bearer_security)) -> By:
    """The key that is calling, as the record names it."""
    network = _client(request)
    if WRONG_KEYS.count(network) >= WRONG_KEYS.limit:
        raise HTTPException(status_code=429, detail="Too many wrong keys. Try again in a minute.")
    key = SiteKeys.verify(auth.credentials) if auth else None
    if key is None:
        WRONG_KEYS.allow(network)
        raise HTTPException(status_code=401, detail=NO_KEY)
    response.headers["Cache-Control"] = "no-store"
    return By(f"key:{key.id}", key.name)


async def _body(request: Request) -> dict:
    """The fields sent. Read here, not by FastAPI: it reads a body before it asks who is
    calling, and its own refusal repeats what was sent."""
    try:
        body = await request.json()
    except (ValueError, RecursionError):
        body = None
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="Send one JSON object")
    theirs = [name for name in PERSON_ONLY if name in body]
    if theirs:
        raise HTTPException(status_code=403, detail=f"Only a person may set this, on the Sites page: {', '.join(theirs)}")
    return body


@contextmanager
def _refusals():
    try:
        yield
    except embed.Refused as error:
        raise _refuse(error)
    except SQLAlchemyError as error:
        # The kind of fault only: the database's own words carry the values being saved.
        log.error("sites by program: %s", type(error).__name__)
        raise HTTPException(status_code=COULD_NOT, detail="That could not be saved. Try again.") from None


def _found(answer):
    if answer is None:
        raise HTTPException(status_code=404, detail="No such site")
    return answer


def _view(site: SiteModel) -> dict:
    """A site as a program sees it. The last three are a person's to change."""
    return {
        **site.model_dump(include={"id", "name", "origins", "agents", "daily_cap", "is_active", "sink_url"}),
        "sink_secret_set": bool(site.sink_secret),
        "transcripts": site.transcripts,
        "terms": bool(site.terms_at),
        "proven": bool(site.proven_at),
    }


@router.get("")
async def list_sites(by: By = Depends(_program)):
    return {"sites": [_view(site) for site in Sites.all()]}


@router.post("", status_code=201)
async def add_site(request: Request, by: By = Depends(_program)):
    """A new site: the answer holds its secret, this once. An id already in use is a 409."""
    fields = await _body(request)
    with _refusals():
        site, secret = Sites.create(fields.pop("id", None), fields, by=by)
    return {**_view(site), "secret": secret}


@router.get("/{site_id}")
async def read_site(site_id: str, by: By = Depends(_program)):
    return _view(_found(Sites.get(site_id)))


@router.patch("/{site_id}")
async def change_site(site_id: str, request: Request, by: By = Depends(_program)):
    """Change the fields sent and no other."""
    fields = await _body(request)
    with _refusals():
        return _view(_found(Sites.update(site_id, fields, by=by)))


@router.post("/{site_id}/secret")
async def renew_secret(site_id: str, by: By = Depends(_program)):
    """A new secret, shown this once. The old one stops working at once."""
    with _refusals():
        return {"id": site_id, "secret": _found(Sites.rotate(site_id, by=by))}
