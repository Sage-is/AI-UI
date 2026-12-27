"""A chat keeps its place in time: only a conversation moves its date, and the dated
list holds it whether it is in a folder or not (models/chats.py, utils/chat_dates.py).

    python3 -B -m unittest sage_is_ai.routers.test_chat_timeline
"""

import contextlib
import copy
import io
import time
import types
import unittest
import uuid

import sage_is_ai.config  # noqa: F401  (runs the migrations, so the tables exist)
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sage_is_ai.internal.db import get_db
from sage_is_ai.models.chats import Chat, Chats
from sage_is_ai.models.folders import FolderForm, Folders
from sage_is_ai.routers import chats, folders
from sage_is_ai.utils import chat_dates
from sage_is_ai.utils.auth import get_verified_user

STARTED = time.time()
MARCH = 1_772_366_400  # 2026-03-01 12:00 UTC


def content(title="Plan", said=("Hello", "Hi there"), at=MARCH):
    """A chat as the browser saves it: a question, its answer, and the branch on screen."""
    messages, parent = {}, None
    for n, words in enumerate(said):
        messages[f"m{n}"] = {
            "id": f"m{n}",
            "parentId": parent,
            "childrenIds": [],
            "content": words,
            "role": "assistant" if n % 2 else "user",
            "timestamp": at + n,
        }
        parent = f"m{n}"
    return {
        "title": title,
        "messages": list(messages.values()),
        "history": {"messages": messages, "currentId": parent},
    }


class Case(unittest.TestCase):
    def setUp(self):
        self.me = f"u-{uuid.uuid4()}"
        app = FastAPI()
        app.include_router(chats.router, prefix="/chats")
        app.include_router(folders.router, prefix="/folders")
        app.state.config = types.SimpleNamespace(USER_PERMISSIONS={})
        app.dependency_overrides[get_verified_user] = lambda: types.SimpleNamespace(
            id=self.me, role="user"
        )
        self.client = TestClient(app)

    def chat(self, at=MARCH, owner=None, chat=None, **columns):
        ident = str(uuid.uuid4())
        with get_db() as db:
            db.add(
                Chat(
                    id=ident,
                    user_id=owner or self.me,
                    title="Plan",
                    chat=content() if chat is None else chat,
                    created_at=MARCH - 60,
                    updated_at=at,
                    **{"archived": False, "pinned": False, "meta": {}, **columns},
                )
            )
            db.commit()
        return ident

    def folder(self, name="Trips", owner=None, parent=None):
        return Folders.insert_new_folder(
            owner or self.me, FolderForm(name=name), parent
        ).id

    def post(self, path, body=None):
        got = self.client.post(path, json=body)
        self.assertEqual(got.status_code, 200, got.text)
        return got.json()

    def dated(self, **params):
        got = self.client.get("/chats/", params=params)
        self.assertEqual(got.status_code, 200, got.text)
        return got.json()

    def date(self, ident):
        return Chats.get_chat_by_id(ident).updated_at


class OnlyAConversationMovesTheDate(Case):
    def setUp(self):
        super().setUp()
        self.ident = self.chat()

    def stays(self):
        self.assertEqual(self.date(self.ident), MARCH)

    def moves(self):
        self.assertGreater(self.date(self.ident), STARTED - 3600)  # a box's clock may step

    def save(self, change):
        body = copy.deepcopy(Chats.get_chat_by_id(self.ident).chat)
        change(body)
        self.post(f"/chats/{self.ident}", {"chat": body})

    def test_filing_and_taking_out(self):
        for folder in (self.folder(), self.folder("Work"), None):
            self.assertEqual(
                self.post(f"/chats/{self.ident}/folder", {"folder_id": folder})[
                    "folder_id"
                ],
                folder,
            )
            self.stays()

    def test_pinning_and_unpinning(self):
        for pinned in (True, False):
            self.assertEqual(self.post(f"/chats/{self.ident}/pin")["pinned"], pinned)
            self.stays()

    def test_archiving_and_bringing_back(self):
        for archived in (True, False):
            self.assertEqual(
                self.post(f"/chats/{self.ident}/archive")["archived"], archived
            )
            self.stays()

    def test_renaming(self):
        self.assertEqual(
            self.post(f"/chats/{self.ident}", {"chat": {"title": "Summer"}})["title"],
            "Summer",
        )
        Chats.update_chat_title_by_id(self.ident, "Autumn")
        self.assertEqual(Chats.get_chat_by_id(self.ident).title, "Autumn")
        self.stays()

    def test_tagging(self):
        self.post(f"/chats/{self.ident}/tags", {"name": "travel"})
        self.post(
            f"/chats/{self.ident}",
            {"chat": {"tags": [{"id": "travel", "name": "travel"}]}},
        )
        self.client.request(
            "DELETE", f"/chats/{self.ident}/tags", json={"name": "travel"}
        )
        self.stays()

    def test_what_hangs_on_a_message_is_not_talk(self):
        self.save(
            lambda c: c["history"]["messages"]["m1"].update(
                annotation={"rating": 1}, done=True
            )
        )
        self.save(lambda c: c["history"].update(currentId="m0"))
        Chats.upsert_message_to_chat_by_id_and_message_id(
            self.ident, "m1", {"followUps": ["And then?"]}
        )
        Chats.add_message_status_to_chat_by_id_and_message_id(
            self.ident, "m1", {"done": True}
        )
        self.save(lambda c: c["history"]["messages"].pop("m1"))
        self.stays()

    def test_a_new_message(self):
        self.save(
            lambda c: c["history"]["messages"].update(
                m2={"id": "m2", "role": "user", "content": "More"}
            )
        )
        self.moves()

    def test_a_new_message_that_says_the_same_again(self):
        self.save(
            lambda c: c["history"]["messages"].update(
                m2={**c["history"]["messages"]["m0"], "id": "m2"}
            )
        )
        self.moves()

    def test_a_regenerated_answer_still_empty(self):
        self.save(
            lambda c: c["history"]["messages"].update(
                m2={"id": "m2", "role": "assistant", "content": ""}
            )
        )
        self.moves()

    def test_an_answer_that_arrives_on_the_server(self):
        Chats.upsert_message_to_chat_by_id_and_message_id(
            self.ident, "m1", {"content": "Hi there, all of it"}
        )
        self.moves()

    def test_an_edited_message(self):
        self.post(f"/chats/{self.ident}/messages/m0", {"content": "Hello again"})
        self.moves()

    def test_changed_files_and_a_merged_answer(self):
        self.save(
            lambda c: c["history"]["messages"]["m0"].update(
                files=[{"type": "file", "id": "f1"}]
            )
        )
        self.moves()
        self.ident = self.chat()
        self.save(
            lambda c: c["history"]["messages"]["m1"].update(
                merged={"status": True, "content": "Both"}
            )
        )
        self.moves()

    def test_a_chat_kept_as_a_plain_list(self):
        self.ident = self.chat(
            chat={"title": "Old", "messages": [{"role": "user", "content": "yes"}]}
        )
        self.post(f"/chats/{self.ident}", {"chat": {"title": "Older"}})
        self.stays()
        self.post(
            f"/chats/{self.ident}",
            {"chat": {"messages": [{"role": "user", "content": "yes"}] * 2}},
        )
        self.moves()

    def test_a_chat_with_nothing_in_it_can_be_saved(self):
        for empty in ({}, {"history": None}, {"history": {"messages": {"m0": None}}}):
            self.ident = self.chat(chat=empty)
            self.save(lambda c: c.update(title="Named"))
            self.assertEqual(Chats.get_chat_by_id(self.ident).title, "Named")
            self.stays()


class TheDatedList(Case):
    def test_filing_keeps_the_place(self):
        first, filed, last = (self.chat(at=MARCH + n) for n in (3, 2, 1))
        folder = self.folder()
        self.post(f"/chats/{filed}/folder", {"folder_id": folder})
        rows = self.dated(page=1)
        self.assertEqual([r["id"] for r in rows], [first, filed, last])
        self.assertEqual([r["folder_id"] for r in rows], [None, folder, None])
        inside = self.client.get("/folders/").json()[0]["items"]["chats"]
        self.assertEqual(
            [(c["id"], c["updated_at"]) for c in inside], [(filed, MARCH + 2)]
        )

    def test_pinned_and_archived_chats_are_not_in_it(self):
        folder = self.folder()
        shown = self.chat(folder_id=folder)
        self.chat(folder_id=folder, pinned=True)
        self.chat(folder_id=folder, archived=True)
        self.assertEqual([r["id"] for r in self.dated()], [shown])

    def test_every_chat_is_on_one_page_and_only_one(self):
        folder = self.folder()
        # Many share a second, as an import leaves them.
        made = [
            self.chat(at=MARCH + n // 50, folder_id=folder if n % 2 else None)
            for n in range(130)
        ]
        pages = [[r["id"] for r in self.dated(page=n)] for n in (1, 2, 3, 4)]
        self.assertEqual([len(p) for p in pages], [60, 60, 10, 0])
        self.assertEqual(sorted(sum(pages, [])), sorted(made))
        self.assertEqual(sum(pages, []), [r["id"] for r in self.dated()])

    def test_another_persons_chats_and_folders_never_show(self):
        theirs = self.folder("Private", owner="someone")
        self.chat(owner="someone", folder_id=theirs)
        mine = self.chat(
            folder_id=theirs
        )  # a stray id names nothing: the name comes from one's own folders
        self.assertEqual([r["id"] for r in self.dated()], [mine])
        self.assertNotIn("Private", self.client.get("/chats/").text)
        self.assertEqual(self.client.get("/folders/").json(), [])


class PuttingOldDatesRight(Case):
    NOW = MARCH + 90 * 86400

    def setUp(self):
        super().setUp()
        with get_db() as db:  # the script reads the whole table
            db.query(Chat).delete()
            db.commit()

    def run_it(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(chat_dates.main(list(args)), 0)
        self.assertNotIn("Plan", out.getvalue())
        return out.getvalue()

    def test_a_dry_run_counts_and_writes_nothing(self):
        ident = self.chat(at=self.NOW)
        self.assertIn("1 to put right", self.run_it())
        self.assertEqual(self.date(ident), self.NOW)

    def test_the_last_message_sets_the_date_and_twice_is_once(self):
        moved = self.chat(at=self.NOW, archived=True)
        right = self.chat(at=MARCH + 1)
        earlier = self.chat(at=MARCH - 500)  # never forward
        silent = self.chat(
            at=self.NOW,
            chat={"title": "Plan", "history": {"messages": {"m0": {"content": "x"}}}},
        )
        for _ in range(2):
            self.run_it("--apply")
            self.assertEqual(
                [self.date(i) for i in (moved, right, earlier, silent)],
                [MARCH + 1, MARCH + 1, MARCH - 500, self.NOW],
            )
        self.assertIn("0 put right", self.run_it("--apply"))

    def test_milliseconds(self):
        messages = self.chat(at=self.NOW, chat=content(at=MARCH * 1000))
        column = self.chat(at=self.NOW * 1000)
        behind = self.chat(at=(MARCH - 500) * 1000)  # another unit, the same moment
        self.run_it("--apply")
        self.assertEqual(
            [self.date(i) for i in (messages, column, behind)],
            [MARCH, MARCH + 1, MARCH - 500],
        )

    def test_more_chats_than_one_batch(self):
        made = [self.chat(at=self.NOW) for _ in range(chat_dates.BATCH * 2 + 3)]
        self.assertIn(f"{len(made)} put right", self.run_it("--apply"))
        self.assertEqual({self.date(i) for i in made}, {MARCH + 1})

    def test_a_chat_someone_talks_in_meanwhile_is_left_alone(self):
        ident = self.chat(at=self.NOW)
        self.assertFalse(chat_dates.put_right(ident, seen=self.NOW - 1, date=MARCH))
        self.assertEqual(self.date(ident), self.NOW)


if __name__ == "__main__":
    unittest.main()
