"""Tickets and receipts for the embedded chat (docs/contracts/embed.md).

A ticket is what the frame holds: at most ten minutes long, stored as a digest,
bound to one site, agent, actor, subject and tool list. It opens the embed
routes and nothing else.

A transcript, in the "aiui" mode, is one chat per conversation, owned by the
site's service account and rewritten whole after each turn.

A receipt is one model call. It is written as a hold before the call, for the
most the call may cost, and settled on what the call did cost. A site's spend
for the day is its settled credits plus its open holds, so two calls at once
cannot both slip under the cap.
"""

import time
import uuid
from typing import Optional

from pydantic import BaseModel, ConfigDict
from sqlalchemy import BigInteger, Boolean, Column, Index, JSON, Text, func

from sage_is_ai.internal.db import Base, get_db
from sage_is_ai.utils import embed

DAY = 24 * 60 * 60
STALE_HOLD = 10 * 60  # a hold whose call never came back stops counting


class EmbedTicket(Base):
    __tablename__ = "embed_ticket"

    id = Column(Text, primary_key=True)
    secret_digest = Column(Text, nullable=False)
    site_id = Column(Text, nullable=False)
    agent_id = Column(Text, nullable=False)
    actor = Column(Text, nullable=False)
    origin = Column(Text, nullable=True)
    conversation = Column(Text, nullable=True)
    subject = Column(JSON, nullable=True)
    tools = Column(JSON, nullable=True)
    ui = Column(JSON, nullable=True)
    transcript = Column(Text, nullable=False)
    privacy = Column(JSON, nullable=True)
    expires_at = Column(BigInteger, nullable=False)
    revoked = Column(Boolean, default=False)
    created_at = Column(BigInteger)
    form_at = Column(BigInteger, nullable=True)  # when this conversation's form reached the sink


class EmbedReceipt(Base):
    __tablename__ = "embed_receipt"
    __table_args__ = (Index("embed_receipt_site_day", "site_id", "created_at"),)

    id = Column(Text, primary_key=True)
    site_id = Column(Text, nullable=False)
    agent_id = Column(Text, nullable=False)
    actor = Column(Text, nullable=False)
    conversation = Column(Text, nullable=True)
    model = Column(Text, nullable=True)
    prompt_tokens = Column(BigInteger, default=0)
    completion_tokens = Column(BigInteger, default=0)
    credits = Column(BigInteger, default=0)
    held = Column(BigInteger, default=0)
    state = Column(Text, nullable=False)  # held, settled or void
    created_at = Column(BigInteger)


class TicketModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    site_id: str
    agent_id: str
    actor: str
    origin: Optional[str] = None
    conversation: Optional[str] = None
    subject: Optional[dict] = None
    tools: Optional[list] = None
    ui: Optional[list] = None
    transcript: str
    privacy: Optional[list] = None
    expires_at: int
    created_at: int = 0


class ReceiptModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    site_id: str
    agent_id: str
    actor: str
    conversation: Optional[str] = None
    model: Optional[str] = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    credits: int = 0
    held: int = 0
    state: str
    created_at: int


class TicketsTable:
    def mint(self, *, site_id: str, agent_id: str, actor: str, transcript: str, ttl: int, **bound) -> tuple[str, int]:
        """A new ticket and when it ends. Tickets long past their end are swept here."""
        now = int(time.time())
        ident = uuid.uuid4().hex
        token, stored = embed.new_token(embed.TICKET_PREFIX, ident)
        with get_db() as db:
            db.query(EmbedTicket).filter(EmbedTicket.expires_at < now - DAY).delete()
            # A conversation's accepted form follows it onto each new ticket.
            talk = bound.get("conversation")
            form_at = (db.query(func.max(EmbedTicket.form_at)).filter_by(site_id=site_id, conversation=talk).scalar()
                       if talk else None)
            db.add(
                EmbedTicket(
                    id=ident,
                    secret_digest=stored,
                    site_id=site_id,
                    agent_id=agent_id,
                    actor=actor,
                    transcript=transcript,
                    expires_at=now + ttl,
                    revoked=False,
                    created_at=now,
                    form_at=form_at,
                    **bound,
                )
            )
            db.commit()
        return token, now + ttl

    def resolve(self, token: str) -> Optional[TicketModel]:
        """The live ticket this token is, else None: wrong kind, unknown, ended or revoked."""
        parts = embed.split_token(embed.TICKET_PREFIX, token)
        if parts is None:
            return None
        with get_db() as db:
            row = db.get(EmbedTicket, parts[0])
            if row is None or row.revoked or row.expires_at <= int(time.time()):
                return None
            if not embed.matches(parts[1], row.secret_digest):
                return None
            return TicketModel.model_validate(row)

    def started(self, site_id: str, conversation: str) -> Optional[int]:
        """When this conversation's first ticket was minted: a chat re-mints as it goes."""
        with get_db() as db:
            first = (db.query(EmbedTicket.created_at)
                     .filter_by(site_id=site_id, conversation=conversation)
                     .order_by(EmbedTicket.created_at).first())
            return first[0] if first else None

    def form_accepted(self, site_id: str, conversation: str) -> None:
        """Mark every ticket of this conversation: its form reached the site's sink."""
        with get_db() as db:
            db.query(EmbedTicket).filter_by(site_id=site_id, conversation=conversation).update({"form_at": int(time.time())})
            db.commit()

    def has_form(self, site_id: str, conversation: Optional[str]) -> bool:
        """Whether this conversation's form was accepted, on any of its tickets."""
        if not conversation:
            return False
        with get_db() as db:
            return (db.query(EmbedTicket.id)
                    .filter(EmbedTicket.site_id == site_id, EmbedTicket.conversation == conversation,
                            EmbedTicket.form_at.isnot(None)).first()) is not None

    def revoke_site(self, site_id: str) -> None:
        with get_db() as db:
            db.query(EmbedTicket).filter_by(site_id=site_id).update({"revoked": True})
            db.commit()


class ReceiptsTable:
    def spent(self, site_id: str, since: Optional[int] = None) -> int:
        """What the site has spent since `since`: settled credits plus holds still open."""
        now = int(time.time())
        since = now - DAY if since is None else since
        with get_db() as db:
            settled = (
                db.query(func.coalesce(func.sum(EmbedReceipt.credits), 0))
                .filter(EmbedReceipt.site_id == site_id, EmbedReceipt.state == "settled", EmbedReceipt.created_at >= since)
                .scalar()
            )
            open_holds = (
                db.query(func.coalesce(func.sum(EmbedReceipt.held), 0))
                .filter(EmbedReceipt.site_id == site_id, EmbedReceipt.state == "held", EmbedReceipt.created_at >= now - STALE_HOLD)
                .scalar()
            )
        return int(settled or 0) + int(open_holds or 0)

    def hold(self, *, site_id: str, agent_id: str, actor: str, conversation: str, amount: int, cap: int) -> Optional[str]:
        """Hold `amount` against the site's day. None when that would pass the cap."""
        if cap and self.spent(site_id) + amount > cap:
            return None
        ident = uuid.uuid4().hex
        with get_db() as db:
            db.add(
                EmbedReceipt(
                    id=ident, site_id=site_id, agent_id=agent_id, actor=actor, conversation=conversation,
                    held=amount, state="held", created_at=int(time.time()),
                )
            )
            db.commit()
        return ident

    def settle(self, receipt_id: str, *, model: str, prompt_tokens: int, completion_tokens: int, multiplier: float) -> int:
        credits = int(round((prompt_tokens + completion_tokens) * multiplier))
        with get_db() as db:
            db.query(EmbedReceipt).filter_by(id=receipt_id).update(
                {"state": "settled", "model": model, "prompt_tokens": prompt_tokens,
                 "completion_tokens": completion_tokens, "credits": credits, "held": 0}
            )
            db.commit()
        return credits

    def void(self, receipt_id: str) -> None:
        with get_db() as db:
            db.query(EmbedReceipt).filter_by(id=receipt_id).update({"state": "void", "held": 0})
            db.commit()

    def by_day(self, site_id: str, days: int = 14) -> list[tuple[str, int, int]]:
        """Each of the last ``days`` days with spend: its date, calls settled and credits."""
        since = int(time.time()) - days * DAY
        totals: dict[str, list[int]] = {}
        with get_db() as db:
            rows = (db.query(EmbedReceipt.created_at, EmbedReceipt.credits)
                    .filter(EmbedReceipt.site_id == site_id, EmbedReceipt.state == "settled", EmbedReceipt.created_at >= since)
                    .all())
        for at, credits in rows:
            day = time.strftime("%Y-%m-%d", time.gmtime(at or 0))
            total = totals.setdefault(day, [0, 0])
            total[0] += 1
            total[1] += int(credits or 0)
        return [(day, calls, credits) for day, (calls, credits) in sorted(totals.items(), reverse=True)]

    def recent(self, site_id: str, limit: int = 20, since: Optional[int] = None,
               until: Optional[int] = None) -> list[ReceiptModel]:
        """The site's newest calls, optionally only those in [since, until)."""
        with get_db() as db:
            query = db.query(EmbedReceipt).filter_by(site_id=site_id)
            if since is not None:
                query = query.filter(EmbedReceipt.created_at >= since)
            if until is not None:
                query = query.filter(EmbedReceipt.created_at < until)
            rows = query.order_by(EmbedReceipt.created_at.desc()).limit(limit).all()
            return [ReceiptModel.model_validate(row) for row in rows]


class TranscriptsTable:
    """The "aiui" mode: AI-UI keeps a conversation as one chat in its own chat table.

    The chat's id comes from the site and the conversation, so each turn finds
    it again; the frame sends the whole conversation, so each turn replaces it.
    Only what the person and the agent said is kept: tool calls and their
    results stay out. ``meta.embed`` says which site, agent and actor it came from.
    """

    def chat_id(self, site_id: str, conversation: str) -> str:
        return str(uuid.uuid5(uuid.NAMESPACE_URL, f"sage-embed:{site_id}:{conversation}"))

    def keep(self, *, site_id: str, site_name: str, agent_id: str, actor: str, conversation: str,
             subject: Optional[dict], messages: list, user_id: str) -> str:
        from sage_is_ai.models.chats import Chat

        ident = self.chat_id(site_id, conversation)
        now = int(time.time())
        said = [m for m in messages if m.get("role") in ("user", "assistant")
                and isinstance(m.get("content"), str) and m["content"].strip()]
        history, parent = {}, None
        for number, message in enumerate(said):
            mid = f"{ident[:8]}-{number}"
            history[mid] = {"id": mid, "parentId": parent, "childrenIds": [], "role": message["role"],
                            "content": message["content"], "timestamp": now,
                            **({"model": agent_id, "models": [agent_id]} if message["role"] == "assistant" else {})}
            if parent:
                history[parent]["childrenIds"].append(mid)
            parent = mid
        first = next((m["content"] for m in said if m["role"] == "user"), "")
        title = f"{site_name}: {' '.join(first.split())[:60]}" if first else site_name
        body = {"title": title, "models": [agent_id], "messages": list(history.values()),
                "history": {"messages": history, "currentId": parent}, "timestamp": now * 1000}
        about = {key: (subject or {}).get(key) for key in ("ref", "title") if (subject or {}).get(key)}
        meta = {"embed": {"site": site_id, "agent": agent_id, "actor": actor, "conversation": conversation,
                          "subject": about}}
        with get_db() as db:
            row = db.get(Chat, ident)
            if row is None:
                db.add(Chat(id=ident, user_id=user_id, title=title, chat=body, meta=meta,
                            created_at=now, updated_at=now, archived=False, pinned=False))
            else:
                row.title, row.chat, row.meta, row.updated_at = title, body, meta, now
            db.commit()
        return ident


EmbedTickets = TicketsTable()
EmbedReceipts = ReceiptsTable()
EmbedTranscripts = TranscriptsTable()
