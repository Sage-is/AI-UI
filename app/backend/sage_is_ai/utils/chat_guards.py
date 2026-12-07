"""What a chat request may name: its own chat, its own sockets, tools it may use.

`/api/chat/completions`, `/api/chat/completed` and `/api/chat/actions/{id}` read
`chat_id` and `session_id` from the request body, and the first reads `tool_ids`.
Until 2026-12-07 a signed-in caller could name a chat, a socket or a tool server
that was not theirs, and the request wrote into that chat, sent events to that
socket, or called that server with its stored key. Each guard here answers one
of those questions, and takes what it checks as arguments so a test needs no app.
"""

import logging

from fastapi import HTTPException, status

from sage_is_ai.models.chats import Chats
from sage_is_ai.utils.access_control import has_access

log = logging.getLogger(__name__)


def refuse_foreign_chat(chat_id, user) -> None:
    """403 when `chat_id` is someone else's stored chat.

    An id with no row passes: a temporary chat has none. An admin passes, as on
    the message routes in `routers/chats.py`.
    """
    if not chat_id or user.role == "admin":
        return
    chat = Chats.get_chat_by_id(chat_id)
    if chat is not None and chat.user_id != user.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail="That chat is not yours."
        )


def own_session(session_id, user_id, pool) -> str | None:
    """`session_id` when it is one of this user's own sockets in `pool`, else None."""
    if session_id and session_id in (pool.get(user_id) or []):
        return session_id
    return None


def _may_read_server(tool_id: str, user, connections) -> bool:
    try:
        connection = connections[int(tool_id.split(":")[1])]
    except (IndexError, ValueError):
        return False
    access = (connection.get("config") or {}).get("access_control", None)
    return has_access(user.id, "read", access)


def allowed_tool_ids(tool_ids, user, model, connections) -> list[str]:
    """The tool ids this caller may use with this model.

    A tool server passes when the caller may read it, or when the model in use
    lists it in `meta.toolIds`: access to that model was checked already, and a
    preset is how an admin hands a private server to the people who may use it.
    Anything else is dropped, so a caller cannot reach a server by naming it.
    """
    if not tool_ids:
        return []
    if user.role == "admin":
        return list(tool_ids)
    info = (model or {}).get("info") or {}
    granted = set((info.get("meta") or {}).get("toolIds") or [])
    kept = []
    for tool_id in tool_ids:
        if (
            not str(tool_id).startswith("server:")
            or tool_id in granted
            or _may_read_server(tool_id, user, connections)
        ):
            kept.append(tool_id)
        else:
            log.warning(f"Dropped tool id {tool_id!r}: not this caller's to use")
    return kept
