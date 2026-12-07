"""Sites: the other websites that may show AI-UI's chat (docs/contracts/embed.md).

A site is a name, the origins its pages are served from, the agents it may use,
and one secret its server mints tickets with. The secret is stored as a digest
and shown once. Each site has a service account of its own, "Site: <name>",
which no one can sign in as: its model calls run and are counted as that account
until people sign in themselves.
"""

import logging
import time
import uuid
from typing import Optional

from pydantic import BaseModel, ConfigDict
from sqlalchemy import BigInteger, Boolean, Column, JSON, Text

from sage_is_ai.internal.db import Base, get_db
from sage_is_ai.models.users import Users
from sage_is_ai.utils import embed

log = logging.getLogger(__name__)

DEFAULT_DAILY_CAP = 200_000  # credits a site may spend in a day
DEFAULT_TRANSCRIPTS = ["host", "none"]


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
    is_active: bool = True
    created_at: int
    updated_at: int


def _clean(fields: dict) -> dict:
    """The fields an admin may set, checked. A bad origin or mode is refused."""
    clean = {}
    if "name" in fields:
        clean["name"] = str(fields["name"]).strip()[:80] or "Site"
    if "origins" in fields:
        clean["origins"] = embed.origins(fields["origins"])
    if "agents" in fields:
        clean["agents"] = [str(agent) for agent in fields["agents"] if str(agent).strip()]
    if "transcripts" in fields:
        modes = [mode for mode in embed.TRANSCRIPTS if mode in (fields["transcripts"] or [])]
        clean["transcripts"] = modes or list(DEFAULT_TRANSCRIPTS)
    if "daily_cap" in fields:
        clean["daily_cap"] = max(0, int(fields["daily_cap"]))
    if "is_active" in fields:
        clean["is_active"] = bool(fields["is_active"])
    if "sink_url" in fields:
        url = str(fields["sink_url"] or "").strip()
        if url and not embed.page_origin(url):
            raise embed.Refused(422, "A sink address starts with https:// or http://")
        clean["sink_url"] = url[:500] or None
    if "sink_secret" in fields and fields["sink_secret"]:
        clean["sink_secret"] = str(fields["sink_secret"])
    return clean


class SitesTable:
    def create(self, site_id: str, fields: dict) -> tuple[SiteModel, str]:
        """A new site and its secret. The secret is returned once and never again."""
        if not embed.SLUG.match(site_id or ""):
            raise embed.Refused(422, "A site id is lowercase letters, digits and dashes")
        if self.get(site_id) is not None:
            raise embed.Refused(409, f"A site called {site_id} already exists")
        clean = _clean({"name": site_id, "origins": [], "agents": [], "transcripts": [], **fields})
        payer = Users.insert_new_user(
            id=str(uuid.uuid4()),
            name=f"Site: {clean['name']}",
            email=f"site-{site_id}@embed.invalid",
            role="user",
        )
        if payer is None:
            raise embed.Refused(500, "The site's service account could not be made")
        token, stored = embed.new_token(embed.SITE_PREFIX, site_id)
        now = int(time.time())
        with get_db() as db:
            row = Site(
                **{
                    "daily_cap": DEFAULT_DAILY_CAP,
                    **clean,
                    "id": site_id,
                    "secret_digest": stored,
                    "redirect_uris": [],
                    "user_id": payer.id,
                    "is_active": True,
                    "created_at": now,
                    "updated_at": now,
                }
            )
            db.add(row)
            db.commit()
            db.refresh(row)
            return SiteModel.model_validate(row), token

    def get(self, site_id: str) -> Optional[SiteModel]:
        with get_db() as db:
            row = db.get(Site, site_id)
            return SiteModel.model_validate(row) if row else None

    def all(self) -> list[SiteModel]:
        with get_db() as db:
            return [SiteModel.model_validate(row) for row in db.query(Site).order_by(Site.id).all()]

    def update(self, site_id: str, fields: dict) -> Optional[SiteModel]:
        clean = _clean(fields)
        with get_db() as db:
            db.query(Site).filter_by(id=site_id).update({**clean, "updated_at": int(time.time())})
            db.commit()
        return self.get(site_id)

    def rotate(self, site_id: str) -> Optional[str]:
        """A new secret for the site; the old one stops working at once."""
        if self.get(site_id) is None:
            return None
        token, stored = embed.new_token(embed.SITE_PREFIX, site_id)
        with get_db() as db:
            db.query(Site).filter_by(id=site_id).update({"secret_digest": stored, "updated_at": int(time.time())})
            db.commit()
        return token

    def verify(self, token: str) -> Optional[SiteModel]:
        """The active site this secret belongs to, else None."""
        parts = embed.split_token(embed.SITE_PREFIX, token)
        if parts is None:
            return None
        site = self.get(parts[0])
        if site is None or not site.is_active or not embed.matches(parts[1], site.secret_digest):
            return None
        return site


Sites = SitesTable()
