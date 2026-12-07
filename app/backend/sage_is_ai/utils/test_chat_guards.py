"""A chat request names only what is the caller's (utils/chat_guards.py; 2026-12-07).

Before, `/api/chat/completions` wrote into any chat named by `chat_id`, sent
events to any socket named by `session_id`, and resolved any `tool_ids` with the
server's stored key. Runs inside the image or the dev container:
    python3 -B -m unittest sage_is_ai.utils.test_chat_guards
"""

import ast
import asyncio
import types
import unittest
from pathlib import Path
from unittest import mock

from fastapi import HTTPException

from sage_is_ai.socket import main as socket_main
from sage_is_ai.utils import chat_guards

MAIN = Path(__file__).resolve().parents[1] / "main.py"
MEMBER = types.SimpleNamespace(id="u1", role="user")
ADMIN = types.SimpleNamespace(id="a1", role="admin")
POOL = {"u1": ["s1", "s2"], "u2": ["s9"]}


def stored(owner):
    return mock.patch.object(
        chat_guards.Chats,
        "get_chat_by_id",
        return_value=owner and types.SimpleNamespace(user_id=owner),
    )


class ForeignChat(unittest.TestCase):
    def test_someone_elses_chat_is_refused(self):
        with stored("u2"), self.assertRaises(HTTPException) as refused:
            chat_guards.refuse_foreign_chat("c1", MEMBER)
        self.assertEqual(refused.exception.status_code, 403)

    def test_an_own_chat_and_a_temporary_chat_pass(self):
        with stored("u1"):
            chat_guards.refuse_foreign_chat("c1", MEMBER)
        with stored(None):  # no row: a temporary chat
            chat_guards.refuse_foreign_chat("local:abc", MEMBER)
        chat_guards.refuse_foreign_chat(None, MEMBER)

    def test_an_admin_passes_as_on_the_message_routes(self):
        with stored("u2") as lookup:
            chat_guards.refuse_foreign_chat("c1", ADMIN)
        lookup.assert_not_called()

    def test_each_chat_route_checks_before_its_first_try(self):
        # The error path inside each route's `try` writes into the chat, so the
        # check has to come first.
        tree = ast.parse(MAIN.read_text())
        for name in ("chat_completion", "chat_completed", "chat_action"):
            route = next(
                node
                for node in ast.walk(tree)
                if isinstance(node, ast.AsyncFunctionDef) and node.name == name
            )
            checks = [
                node.lineno
                for node in ast.walk(route)
                if isinstance(node, ast.Call)
                and getattr(node.func, "id", "") == "refuse_foreign_chat"
            ]
            first_try = min(
                node.lineno for node in ast.walk(route) if isinstance(node, ast.Try)
            )
            self.assertTrue(checks and checks[0] < first_try, name)


class OwnSession(unittest.TestCase):
    def test_only_a_socket_of_the_same_user_counts(self):
        self.assertEqual(chat_guards.own_session("s1", "u1", POOL), "s1")
        self.assertIsNone(chat_guards.own_session("s9", "u1", POOL))
        self.assertIsNone(chat_guards.own_session(None, "u1", POOL))
        self.assertIsNone(chat_guards.own_session("s1", "nobody", POOL))

    def test_events_reach_only_the_callers_own_sockets(self):
        info = {"user_id": "u1", "session_id": "s9", "chat_id": "c", "message_id": "m"}
        emit = mock.AsyncMock()
        with (
            mock.patch.object(socket_main, "USER_POOL", POOL),
            mock.patch.object(socket_main.sio, "emit", emit),
        ):
            asyncio.run(
                socket_main.get_event_emitter(info, update_db=False)({"type": "x"})
            )
        self.assertEqual({call.kwargs["to"] for call in emit.call_args_list}, {"s1", "s2"})

    def test_a_call_to_someone_elses_socket_is_refused(self):
        call = mock.AsyncMock(return_value={"status": True})
        with (
            mock.patch.object(socket_main, "USER_POOL", POOL),
            mock.patch.object(socket_main.sio, "call", call),
        ):
            foreign = socket_main.get_event_call({"user_id": "u1", "session_id": "s9"})
            with self.assertRaises(PermissionError):
                asyncio.run(foreign({"type": "execute:python"}))
            call.assert_not_called()
            own = socket_main.get_event_call({"user_id": "u1", "session_id": "s2"})
            asyncio.run(own({"type": "x"}))
        self.assertEqual(call.call_args.kwargs["to"], "s2")


class ToolIds(unittest.TestCase):
    connections = [
        {"config": {"access_control": None}},  # server:0, open to every reader
        {"config": {"access_control": {"read": {"user_ids": [], "group_ids": []}}}},
        {"config": {"access_control": {"read": {"user_ids": ["u1"], "group_ids": []}}}},
    ]

    def allowed(self, tool_ids, user=MEMBER, model=None):
        with mock.patch(
            "sage_is_ai.utils.access_control.Groups.get_groups_by_member_id",
            return_value=[],
        ):
            return chat_guards.allowed_tool_ids(tool_ids, user, model, self.connections)

    def test_a_private_server_cannot_be_reached_by_naming_it(self):
        self.assertEqual(self.allowed(["server:0", "server:1", "server:2"]), ["server:0", "server:2"])

    def test_the_model_in_use_hands_its_own_servers_on(self):
        preset = {"info": {"meta": {"toolIds": ["server:1"]}}}
        self.assertEqual(self.allowed(["server:1"], model=preset), ["server:1"])
        self.assertEqual(self.allowed(["server:1"], model={"info": {"meta": {}}}), [])

    def test_an_admin_keeps_every_id(self):
        self.assertEqual(self.allowed(["server:1"], user=ADMIN), ["server:1"])

    def test_an_id_with_no_server_is_dropped(self):
        self.assertEqual(self.allowed(["server:9", "server:x"]), [])
        self.assertEqual(self.allowed(None), [])


if __name__ == "__main__":
    unittest.main()
