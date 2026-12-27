"""Deleting a folder: what is inside is counted on the server, the chats stay unless the
caller says otherwise, and it happens whole or not at all (models/folders.py).

    python3 -B -m unittest sage_is_ai.routers.test_folder_deletion
"""

import unittest

from sqlalchemy import event

from sage_is_ai.internal.db import engine, get_db
from sage_is_ai.models.chats import Chat, Chats
from sage_is_ai.models.folders import Folder, Folders
from sage_is_ai.models.tags import Tags
from sage_is_ai.routers.test_chat_timeline import MARCH, Case


class DeletingAFolder(Case):
    def setUp(self):
        super().setUp()
        self.allow(True)
        self.trips = self.folder()
        self.lisbon = self.folder("Lisbon", parent=self.trips)
        self.trams = self.folder("Trams", parent=self.lisbon)
        self.plain = self.chat(folder_id=self.trips)
        self.pinned = self.chat(folder_id=self.trips, pinned=True)
        self.deep = self.chat(folder_id=self.trams)
        self.archived = self.chat(folder_id=self.lisbon, archived=True)
        self.inside = (self.plain, self.pinned, self.deep, self.archived)
        self.outside = self.chat(folder_id=self.folder("Work"))

    def allow(self, delete):
        self.client.app.state.config.USER_PERMISSIONS = {"chat": {"delete": delete}}

    def delete(self, folder=None, **params):
        return self.client.delete(f"/folders/{folder or self.trips}", params=params)

    def contents(self, folder=None):
        return self.client.get(f"/folders/{folder or self.trips}/contents")

    def folders(self):
        return {f.name for f in Folders.get_folders_by_user_id(self.me)}

    def kept(self, folder=None):
        """Every chat is there, on its day, and as it was but for its folder."""
        rows = [Chats.get_chat_by_id(i) for i in self.inside]
        self.assertEqual(
            [(r.updated_at, r.pinned, r.archived) for r in rows],
            [(MARCH, i == self.pinned, i == self.archived) for i in self.inside],
        )
        if folder is None:
            self.assertEqual({r.folder_id for r in rows}, {None})
        self.assertIsNotNone(Chats.get_chat_by_id(self.outside).folder_id)

    def test_the_server_counts_every_level(self):
        self.assertEqual(
            self.contents().json(),
            {"chats": 4, "archived_chats": 1, "folders": 2, "can_delete_chats": True},
        )
        self.assertEqual(
            self.contents(self.trams).json(),
            {"chats": 1, "archived_chats": 0, "folders": 0, "can_delete_chats": True},
        )

    def test_keeping_the_chats(self):
        self.assertEqual(self.delete(chats="keep").status_code, 200)
        self.kept()
        self.assertEqual(self.folders(), {"Work"})
        self.assertEqual(
            {r["id"] for r in self.dated()}, {self.plain, self.deep, self.outside}
        )

    def test_a_caller_that_does_not_say_keeps_them(self):
        self.assertEqual(self.delete().status_code, 200)
        self.kept()
        self.assertEqual(self.folders(), {"Work"})

    def test_a_choice_that_is_neither_does_nothing(self):
        self.assertEqual(self.delete(chats="all").status_code, 422)
        self.kept(folder="as it was")
        self.assertEqual(self.folders(), {"Trips", "Lisbon", "Trams", "Work"})

    def test_deleting_the_chats_as_one_chat_is_deleted(self):
        copy = Chats.insert_shared_chat_by_chat_id(self.deep).id
        other = Chats.insert_shared_chat_by_chat_id(self.outside).id
        for ident, tag in (
            (self.plain, "sea"),
            (self.plain, "sun"),
            (self.outside, "sun"),
        ):
            Chats.add_chat_tag_by_id_and_user_id_and_tag_name(ident, self.me, tag)
        self.assertEqual(self.delete(chats="delete").status_code, 200)
        self.assertEqual(
            [Chats.get_chat_by_id(i) for i in (*self.inside, copy)], [None] * 5
        )
        self.assertIsNotNone(Chats.get_chat_by_id(self.outside))
        self.assertIsNotNone(Chats.get_chat_by_id(other))
        self.assertEqual([t.name for t in Tags.get_tags_by_user_id(self.me)], ["sun"])
        self.assertEqual(self.folders(), {"Work"})

    def test_without_the_right_the_chats_can_only_be_kept(self):
        self.allow(False)
        self.assertIs(self.contents().json()["can_delete_chats"], False)
        self.assertEqual(self.delete(chats="delete").status_code, 403)
        self.kept(folder="as it was")
        self.assertIn("Trips", self.folders())
        self.assertEqual(self.delete().status_code, 200)
        self.kept()

    def test_another_persons_folder(self):
        theirs = self.folder("Private", owner="someone")
        chat = self.chat(owner="someone", folder_id=theirs)
        for got in (
            self.contents(theirs),
            self.delete(theirs),
            self.delete(theirs, chats="delete"),
        ):
            self.assertEqual(got.status_code, 404)
        self.assertEqual(Chats.get_chat_by_id(chat).folder_id, theirs)
        # A stranger's chat that names my folder is not mine to count or delete.
        stray = self.chat(owner="someone", folder_id=self.trips)
        self.assertEqual(self.contents().json()["chats"], 4)
        self.delete(chats="delete")
        self.assertIsNotNone(Chats.get_chat_by_id(stray))

    def test_a_failure_half_way_changes_nothing(self):
        copy = Chats.insert_shared_chat_by_chat_id(self.deep).id
        Chats.add_chat_tag_by_id_and_user_id_and_tag_name(self.plain, self.me, "sea")

        def fail(conn, cursor, statement, *rest):
            if statement.lstrip().upper().startswith("DELETE FROM FOLDER"):
                raise OSError("the disk is full")

        event.listen(engine, "before_cursor_execute", fail)
        self.addCleanup(event.remove, engine, "before_cursor_execute", fail)
        for choice in ("keep", "delete"):
            self.assertEqual(self.delete(chats=choice).status_code, 400)
            self.kept(folder="as it was")
            self.assertEqual(
                [Chats.get_chat_by_id(i).folder_id for i in self.inside],
                [self.trips, self.trips, self.trams, self.lisbon],
            )
            self.assertIsNotNone(Chats.get_chat_by_id(copy))
            self.assertEqual(len(Tags.get_tags_by_user_id(self.me)), 1)
            self.assertEqual(self.folders(), {"Trips", "Lisbon", "Trams", "Work"})

    def test_folders_that_hold_each_other_end(self):
        with get_db() as db:
            db.query(Folder).filter_by(id=self.trips).update({"parent_id": self.trams})
            db.commit()
        self.assertEqual(self.contents().json()["folders"], 2)
        self.assertEqual(self.delete().status_code, 200)
        self.assertEqual(self.folders(), {"Work"})


class DeletingAChat(Case):
    def test_a_shared_copy_goes_only_with_its_owners_chat(self):
        theirs = self.chat(owner="somebody-else")
        Chats.insert_shared_chat_by_chat_id(theirs)
        self.assertFalse(Chats.delete_chat_by_id_and_user_id(theirs, self.me))
        self.assertTrue(self.shared(theirs))
        self.assertTrue(Chats.delete_chat_by_id_and_user_id(theirs, "somebody-else"))
        self.assertFalse(self.shared(theirs))

    def shared(self, ident):
        with get_db() as db:
            return db.query(Chat).filter_by(user_id=f"shared-{ident}").count()


if __name__ == "__main__":
    unittest.main()
