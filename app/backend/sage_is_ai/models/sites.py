"""Sites: the other websites that may show AI-UI's chat (docs/contracts/embed.md).

A site is a name, the origins its pages are served from, the agents it may use,
and one secret its server mints tickets with. The secret is stored as a digest
and shown once. Each site has a service account of its own, "Site: <name>",
which no one can sign in as: its model calls run and are counted as that account
until people sign in themselves.

A person changes a site on the Sites page; an admin's own program changes one
through routers/embed_sites.py, with a key of its own. Both come through `Sites`
here, so both meet the same checks and leave the same record (`SiteChanges`).
"""

import logging
import secrets
import time
import uuid
from typing import NamedTuple, Optional

from pydantic import BaseModel, ConfigDict
from sqlalchemy import BigInteger, Boolean, Column, Integer, JSON, Text
from sqlalchemy.exc import IntegrityError

from sage_is_ai.internal.db import Base, get_db
from sage_is_ai.models.embed import EmbedTickets
from sage_is_ai.models.models import Models
from sage_is_ai.models.users import Users
from sage_is_ai.utils import embed

log = logging.getLogger(__name__)

DEFAULT_DAILY_CAP = 200_000  # credits a site may spend in a day
DEFAULT_TRANSCRIPTS = ["none"]  # a new site starts private; a person ticks who else may keep a copy
MAX_DAILY_CAP = 10**12


class Site(Base):
    __tablename__ = "site"

    id = Column(Text, primary_key=True)  # a slug: it is in the script tag
    name = Column(Text, nullable=False)
    secret_digest = Column(Text, nullable=False)
    origins = Column(JSON, nullable=False)  # ["https://site.example"]
    redirect_uris = Column(JSON, nullable=True)  # reserved for sign-in
    agents = Column(JSON, nullable=False)  # the agent ids this site may use
    transcripts = Column(JSON, nullable=False)  # the modes this site allows
    daily_cap = Column(BigInteger, nullable=False)
    sink_url = Column(Text, nullable=True)
    sink_secret = Column(Text, nullable=True)  # signs sink events, so kept whole
    user_id = Column(Text, nullable=False)  # the service account that pays
    proof_token = Column(Text, nullable=True)  # the words its /.well-known/sage-embed.txt must hold
    proven_at = Column(BigInteger, nullable=True)
    terms_at = Column(BigInteger, nullable=True)  # when its owner accepted the terms
    is_active = Column(Boolean, default=True)
    created_at = Column(BigInteger)
    updated_at = Column(BigInteger)


class SiteModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    secret_digest: str
    origins: list[str] = []
    redirect_uris: Optional[list[str]] = None
    agents: list[str] = []
    transcripts: list[str] = []
    daily_cap: int = DEFAULT_DAILY_CAP
    sink_url: Optional[str] = None
    sink_secret: Optional[str] = None
    user_id: str
    proof_token: Optional[str] = None
    proven_at: Optional[int] = None
    terms_at: Optional[int] = None
    is_active: bool = True
    created_at: int
    updated_at: int


class SiteKey(Base):
    """One program's key to the Sites API. Its row stays when it is ended, so the record still names it."""

    __tablename__ = "site_key"

    id = Column(Text, primary_key=True)
    name = Column(Text, nullable=False)
    secret_digest = Column(Text, nullable=False)
    made_by = Column(Text, nullable=False)
    created_at = Column(BigInteger, nullable=False)
    ended_at = Column(BigInteger, nullable=True)


class SiteKeyModel(BaseModel):
    """A key without its digest, so no page or answer can carry one."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    made_by: str
    created_at: int
    ended_at: Optional[int] = None


class SiteChange(Base):
    """One change to a site: who, what (the new values, never a secret) and when."""

    __tablename__ = "site_change"

    id = Column(Integer, primary_key=True)  # counts up, so it is the order things happened in
    at = Column(BigInteger, nullable=False)
    by_id = Column(Text, nullable=False)
    by_name = Column(Text, nullable=False)
    site_id = Column(Text, nullable=False)
    action = Column(Text, nullable=False)  # added, changed, secret or deleted
    fields = Column(JSON, nullable=False)


class SiteChangeModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    at: int
    by_id: str
    by_name: str
    site_id: str
    action: str
    fields: dict


class By(NamedTuple):
    """Who makes a change, as the record names them: `key:<id>` or `user:<id>`, and the name."""

    id: str
    name: str


SERVER = By("server", "This server")


def embed_agents() -> list[dict]:
    """Every agent an admin has switched on for other sites: the only ones a site may use."""
    found = []
    for agent in Models.get_all_models():
        settings = agent.meta.model_dump().get("embed") or {}
        if settings.get("enabled"):
            found.append({"id": agent.id, "name": agent.name, "kind": settings.get("kind") or "team",
                          "forms": sorted(embed.forms_of(settings))})
    return sorted(found, key=lambda row: row["name"].lower())


# Every field a site takes, and the one kind of value it holds.
FIELDS = {
    "name": (str, "text"), "origins": (list, "a list of text"), "agents": (list, "a list of text"),
    "transcripts": (list, "a list of text"), "daily_cap": (int, "a whole number"), "is_active": (bool, "true or false"),
    "sink_url": (str, "text"), "sink_secret": (str, "text"), "terms": (bool, "true or false"),
}


def _clean(fields: dict) -> dict:
    """The fields of a site, checked: the one place, for the page and the API alike. An
    unknown field, a wrong kind of value, a bad address or an agent that is not set up
    is refused by name, and never dropped or guessed at."""
    unknown = sorted(set(fields) - set(FIELDS))
    if unknown:
        raise embed.Refused(422, f"A site has no such field: {', '.join(unknown)}")
    clean = dict(fields)
    if clean.get("sink_url", "") is None:
        clean["sink_url"] = ""
    for name, value in clean.items():
        kind, words = FIELDS[name]
        # `type`, not `isinstance`: True is an int to Python, and "false" is true to bool().
        if type(value) is not kind or (kind is list and any(type(item) is not str for item in value)):
            raise embed.Refused(422, f"{name} must be {words}")
    if "name" in clean:
        clean["name"] = clean["name"].strip()[:80]
        if not clean["name"]:
            raise embed.Refused(422, "name is empty: a site needs a name")
    if "origins" in clean:
        clean["origins"] = embed.origins(clean["origins"])
    if clean.get("agents"):
        ready = {agent["id"] for agent in embed_agents()}
        missing = [agent for agent in clean["agents"] if agent not in ready]
        if missing:
            raise embed.Refused(422, f"Not set up for websites: {', '.join(missing)}. Switch the agent on from its Embed page first")
        clean["agents"] = list(dict.fromkeys(clean["agents"]))
    if "transcripts" in clean:
        strange = [mode for mode in clean["transcripts"] if mode not in embed.TRANSCRIPTS]
        if strange:
            raise embed.Refused(422, f"No such choice for who may keep a copy: {', '.join(strange)}")
        clean["transcripts"] = [mode for mode in embed.TRANSCRIPTS if mode in clean["transcripts"]]
        if not clean["transcripts"]:
            raise embed.Refused(422, "tick at least one choice for who may keep a copy of each chat")
    if "daily_cap" in clean and not 0 <= clean["daily_cap"] <= MAX_DAILY_CAP:
        raise embed.Refused(422, f"daily_cap must be from 0 (no limit) to {MAX_DAILY_CAP}")
    if "sink_url" in clean:
        url = clean["sink_url"].strip()
        if url and not embed.page_origin(url):
            raise embed.Refused(422, "A sink address starts with https:// or http://")
        if len(url) > 500:
            raise embed.Refused(422, "sink_url is longer than 500 characters")
        clean["sink_url"] = url or None
    if "sink_secret" in clean and not clean["sink_secret"]:
        raise embed.Refused(422, "sink_secret is empty: leave it out to keep the saved one")
    return clean


def _shown(fields: dict) -> dict:
    """New values as the record keeps them. An intake address may carry a token in its
    path or query, so only its host is kept; a shared secret is only said to be new."""
    shown = dict(fields)
    if shown.get("sink_url"):
        shown["sink_url"] = f"{embed.page_origin(shown['sink_url'])}/…"
    if "sink_secret" in shown:
        shown["sink_secret"] = "a new one, not shown"
    for stamp in ("terms_at", "proven_at"):
        if stamp in shown:
            shown[stamp] = bool(shown[stamp])
    return shown


def _record(db, by: By, site_id: str, action: str, fields: Optional[dict] = None) -> None:
    """Write a change in the same transaction that makes it: neither is saved without the other."""
    db.add(SiteChange(at=int(time.time()), by_id=by.id, by_name=by.name,
                      site_id=site_id, action=action, fields=_shown(fields or {})))


def needs_proof(site: "SiteModel") -> list[str]:
    """The origins a site must prove it holds: every one but a development host's."""
    return [origin for origin in site.origins or [] if not embed.local_origin(origin)]


def public_refusal(site: "SiteModel") -> Optional[str]:
    """Why a site may not run a public chat yet, or None when it may."""
    if not site.terms_at:
        return "This site's owner has not accepted the terms"
    if needs_proof(site) and not site.proven_at:
        return "This site has not proven it holds its domain"
    return None


class SitesTable:
    def create(self, site_id: str, fields: dict, by: By = SERVER) -> tuple[SiteModel, str]:
        """A new site and its secret. The secret is returned once and never again."""
        if not isinstance(site_id, str) or not embed.SLUG.fullmatch(site_id):
            raise embed.Refused(422, "A site id is lowercase letters, digits and dashes")
        taken = embed.Refused(409, f"A site called {site_id} already exists")
        if self.get(site_id) is not None:
            raise taken
        now = int(time.time())
        clean = {"daily_cap": DEFAULT_DAILY_CAP,
                 **_clean({"name": site_id, "origins": [], "agents": [], "transcripts": DEFAULT_TRANSCRIPTS, **fields})}
        if clean.pop("terms", False):
            clean["terms_at"] = now
        payer = Users.insert_new_user(
            id=str(uuid.uuid4()),
            name=f"Site: {clean['name']}",
            email=f"site-{site_id}@embed.invalid",
            role="user",
        )
        if payer is None:
            raise embed.Refused(500, "The site's service account could not be made")
        token, stored = embed.new_token(embed.SITE_PREFIX, site_id)
        with get_db() as db:
            row = Site(
                **{
                    "is_active": True,
                    **clean,
                    "id": site_id,
                    "secret_digest": stored,
                    "redirect_uris": [],
                    "user_id": payer.id,
                    "proof_token": secrets.token_urlsafe(24),
                    "created_at": now,
                    "updated_at": now,
                }
            )
            db.add(row)
            _record(db, by, site_id, "added", {name: value for name, value in clean.items() if value not in (None, [])})
            try:
                db.commit()
            except IntegrityError:
                # Someone else added it since the look above. Theirs stands, and this one leaves nothing.
                db.rollback()
                Users.delete_user_by_id(payer.id)
                raise taken from None
            return SiteModel.model_validate(row), token

    def get(self, site_id: str) -> Optional[SiteModel]:
        with get_db() as db:
            row = db.get(Site, site_id)
            return SiteModel.model_validate(row) if row else None

    def all(self) -> list[SiteModel]:
        with get_db() as db:
            return [SiteModel.model_validate(row) for row in db.query(Site).order_by(Site.id).all()]

    def _change(self, site_id: str, by: By, new_values) -> Optional[SiteModel]:
        """Set what `new_values(row)` names and record what is truly new; the site as it now stands."""
        with get_db() as db:
            row = db.get(Site, site_id, with_for_update=True)
            if row is None:
                return None
            changed = {name: value for name, value in new_values(row).items() if getattr(row, name) != value}
            if changed:
                for name, value in {**changed, "updated_at": int(time.time())}.items():
                    setattr(row, name, value)
                _record(db, by, site_id, "changed", changed)
                db.commit()
            return SiteModel.model_validate(row)

    def update(self, site_id: str, fields: dict, by: By = SERVER) -> Optional[SiteModel]:
        clean = _clean(fields)

        def new_values(row) -> dict:
            values = dict(clean)
            if "terms" in values:
                values["terms_at"] = (row.terms_at or int(time.time())) if values.pop("terms") else None
            if "origins" in values and set(values["origins"]) != set(row.origins or []):
                values["proven_at"] = None  # a new origin is proven afresh
            return values

        site = self._change(site_id, by, new_values)
        if site is not None and clean.get("is_active") is False:
            EmbedTickets.revoke_site(site_id)  # off ends the open chats, whoever switched it off
        return site

    def proof_for(self, site_id: str) -> Optional[str]:
        """The site's proof words, made the first time they are asked for."""
        site = self.get(site_id)
        if site is None:
            return None
        if site.proof_token:
            return site.proof_token
        token = secrets.token_urlsafe(24)
        with get_db() as db:
            db.query(Site).filter_by(id=site_id).update({"proof_token": token})
            db.commit()
        return token

    def proven(self, site_id: str, checked: Optional[list[str]] = None, by: By = SERVER) -> bool:
        """Mark the domain proven. `checked` names the origins whose files were read: when the
        site's have changed since, nothing is proven."""
        def new_values(row) -> dict:
            same = checked is None or set(checked) == set(row.origins or [])
            return {"proven_at": int(time.time())} if same else {}

        site = self._change(site_id, by, new_values)
        return bool(site and site.proven_at)

    def rotate(self, site_id: str, by: By = SERVER) -> Optional[str]:
        """A new secret for the site; the old one stops working at once."""
        token, stored = embed.new_token(embed.SITE_PREFIX, site_id)
        with get_db() as db:
            row = db.get(Site, site_id, with_for_update=True)
            if row is None:
                return None
            row.secret_digest, row.updated_at = stored, int(time.time())
            _record(db, by, site_id, "secret")
            db.commit()
        return token

    def delete(self, site_id: str, by: By = SERVER) -> bool:
        """Remove the site; its secret stops working with it. Its receipts stay, as the spend's record."""
        with get_db() as db:
            gone = db.query(Site).filter_by(id=site_id).delete()
            if gone:
                _record(db, by, site_id, "deleted")
            db.commit()
        return bool(gone)

    def verify(self, token: str) -> Optional[SiteModel]:
        """The active site this secret belongs to, else None."""
        parts = embed.split_token(embed.SITE_PREFIX, token)
        if parts is None:
            return None
        site = self.get(parts[0])
        if site is None or not site.is_active or not embed.matches(parts[1], site.secret_digest):
            return None
        return site


class SiteKeysTable:
    def add(self, name: str, by: By) -> tuple[SiteKeyModel, str]:
        """A new key and its token. The token is returned once and never again."""
        name = " ".join(str(name or "").split())[:80]
        if not name:
            raise embed.Refused(422, "A key needs a name, so you can end it without the others")
        if any(key.name.lower() == name.lower() and not key.ended_at for key in self.all()):
            raise embed.Refused(409, f"There is already a key called {name}")
        ident = uuid.uuid4().hex[:12]
        token, stored = embed.new_token(embed.KEY_PREFIX, ident)
        with get_db() as db:
            row = SiteKey(id=ident, name=name, secret_digest=stored, made_by=by.name, created_at=int(time.time()))
            db.add(row)
            db.commit()
            return SiteKeyModel.model_validate(row), token

    def all(self) -> list[SiteKeyModel]:
        with get_db() as db:
            rows = db.query(SiteKey).order_by(SiteKey.created_at.desc(), SiteKey.id).all()
            return [SiteKeyModel.model_validate(row) for row in rows]

    def any(self) -> bool:
        """Whether an admin ever made a key: until then the API is not there."""
        with get_db() as db:
            return db.query(SiteKey.id).first() is not None

    def end(self, key_id: str) -> Optional[SiteKeyModel]:
        """End a key for good. None when there is no such key still open."""
        with get_db() as db:
            row = db.get(SiteKey, key_id)
            if row is None or row.ended_at:
                return None
            row.ended_at = int(time.time())
            db.commit()
            return SiteKeyModel.model_validate(row)

    def verify(self, token: str) -> Optional[SiteKeyModel]:
        """The key this token is, else None: wrong kind, unknown, wrong or ended."""
        parts = embed.split_token(embed.KEY_PREFIX, token)
        if parts is None:
            return None
        with get_db() as db:
            row = db.get(SiteKey, parts[0])
            right = embed.matches(parts[1], row.secret_digest if row else "")
            return SiteKeyModel.model_validate(row) if row and right and not row.ended_at else None


class SiteChangesTable:
    def recent(self, limit: int = 20) -> list[SiteChangeModel]:
        """The newest changes to every site, newest first."""
        with get_db() as db:
            rows = db.query(SiteChange).order_by(SiteChange.id.desc()).limit(limit).all()
            return [SiteChangeModel.model_validate(row) for row in rows]


Sites = SitesTable()
SiteKeys = SiteKeysTable()
SiteChanges = SiteChangesTable()
