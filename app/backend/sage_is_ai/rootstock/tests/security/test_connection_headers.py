"""An admin's headers on a model connection, through the whole box (utils/connection_headers.py).

The mock provider sees one opaque value on every call of one chat (the answer, its title,
its tags, its follow-ups), another in the next chat, and none on a call without a chat. A
secret value reaches the provider and never a browser. Runs against RS_BASE_URL.
"""

from __future__ import annotations

import json
import unittest
import uuid

from ._fixtures import mock_saw
from ._http import admin, connect_mock

TASKS = ("title", "tags", "follow_ups", "queries", "emoji")


class ConnectionHeaders(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.admin = admin()
        connect_mock(cls.admin)
        cls.before = cls.admin.get("/openai/config").json()
        cls.secret = f"hush-{uuid.uuid4().hex}"
        cls.save([{"name": "X-Talk", "value": "{conversation}"}, {"name": "X-Hush", "value": cls.secret, "secret": True}])

    @classmethod
    def tearDownClass(cls):
        cls.admin.post("/openai/config/update", cls.before)
        cls.admin.get("/api/models")

    @classmethod
    def save(cls, headers):
        answer = cls.admin.post("/openai/config/update", {**cls.before, "OPENAI_API_CONFIGS": {"0": {"headers": headers}}})
        cls.admin.get("/api/models")
        return answer

    def sent(self, marker, count):
        """The X-Talk of the mock's requests that carry this marker."""
        seen = [{k.lower(): v for k, v in q["headers"].items()} for q in mock_saw(marker)]
        self.assertEqual(len(seen), count)
        self.assertEqual({h.get("x-hush") for h in seen}, {self.secret})
        self.assertNotIn(marker.removeprefix("say-"), str(seen))
        return {h.get("x-talk") for h in seen}

    def chat(self, ident, named=True):
        """One chat's answer and its side calls; its words and its id carry the same marker."""
        body = {"model": "mock-echo", "messages": [{"role": "user", "content": f"say-{ident}"}], "stream": False}
        if named:
            body["chat_id"] = ident
        self.assertEqual(self.admin.post("/api/chat/completions", dict(body)).status, 200)
        done = 1
        for task in TASKS:
            prompt = {"prompt": f"say-{ident}", "type": "web_search"}
            done += self.admin.post(f"/api/v1/tasks/{task}/completions", {**body, **prompt}).status == 200
        return done

    def test_one_value_for_one_chat_on_every_call(self):
        one, two, none = (uuid.uuid4().hex for _ in range(3))
        values = [self.sent(f"say-{ident}", self.chat(ident, named=ident != none)) for ident in (one, two, none)]
        self.assertGreater(self.chat(uuid.uuid4().hex), 3, "the box made too few side calls to tell anything")
        self.assertEqual([len(v) for v in values], [1, 1, 1])
        self.assertEqual(values[2], {None})
        self.assertNotEqual(values[0], values[1])
        self.assertRegex(values[0].pop(), r"^[0-9a-f]{32}$")

    def test_the_secret_is_shown_nowhere(self):
        for path in ("/openai/config", "/api/v1/configs/export", "/api/models", "/api/config"):
            self.assertNotIn(self.secret, self.admin.get(path).text, path)

    def test_a_forbidden_header_is_refused_and_nothing_is_saved(self):
        before = self.admin.get("/openai/config").json()
        answer = self.save([{"name": "authorization", "value": "Bearer x"}])
        self.assertEqual(answer.status, 400)
        self.assertIn("AI-UI sets it itself", json.dumps(answer.json()))
        self.assertEqual(self.admin.get("/openai/config").json(), before)


if __name__ == "__main__":
    unittest.main()
