"""Put each chat back on the day it was last talked in.

Before 3.6.0, filing, pinning, archiving and renaming a chat moved it to Today. This
sets a chat's date to the time of its last message, only where that is earlier. A chat
whose messages carry no time is left as it is. An admin runs it by hand inside the box:

    python3 -m sage_is_ai.utils.chat_dates            # counts, writes nothing
    python3 -m sage_is_ai.utils.chat_dates --apply    # writes

It prints counts only, reads a few chats at a time, and is safe to run twice or while
people work. An edited message keeps the time it was written, so run it once, soon
after the upgrade: later it would also move back a chat whose last talk was an edit.
"""

import argparse
import os
import sys

# The server's key signs logins and nothing here; `docker exec` does not carry it.
os.environ["WEBUI_SECRET_KEY"] = os.environ.get("WEBUI_SECRET_KEY") or "not-used-here"

from sage_is_ai.internal.db import get_db  # noqa: E402
from sage_is_ai.models.chats import Chat, messages_of  # noqa: E402

BATCH = 50  # one chat can hold megabytes


def seconds(moment) -> int:
    """A stored time in seconds. Older chats hold milliseconds. 0 when it is no time."""
    if (
        isinstance(moment, bool)
        or not isinstance(moment, (int, float))
        or not moment > 0
    ):
        return 0
    return int(moment / 1000 if moment > 10**11 else moment)


def right_date(chat, date: int) -> int:
    """The earlier of the date it has and its last message, in seconds."""
    last = max(
        (seconds(m.get("timestamp")) for m in messages_of(chat).values()), default=0
    )
    return min(last, seconds(date)) if last else date


def put_right(ident: str, seen: int, date: int) -> bool:
    """Only if nobody has talked in the chat since it was read."""
    with get_db() as db:
        changed = (
            db.query(Chat)
            .filter_by(id=ident, updated_at=seen)
            .update({"updated_at": date})
        )
        db.commit()
        return bool(changed)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--apply", action="store_true", help="write; without it, only count"
    )
    apply = parser.parse_args(argv).apply
    read = found = days = 0
    last = ""
    while True:
        with get_db() as db:
            rows = (
                db.query(Chat.id, Chat.updated_at, Chat.chat)
                .filter(Chat.id > last)
                .order_by(Chat.id)
                .limit(BATCH)
                .all()
            )
        if not rows:
            break
        for last, seen, chat in rows:
            read += 1
            date = right_date(chat, seen)
            if date != seen and (not apply or put_right(last, seen, date)):
                found += 1
                days += seconds(seen) - date >= 86400
    print(
        f"{read} chats read, {found} {'put right' if apply else 'to put right'}, {days} of them by a day or more."
        + ("" if apply else " Nothing was written; add --apply to write.")
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
