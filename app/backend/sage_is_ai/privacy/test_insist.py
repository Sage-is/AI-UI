"""A caller insists on the privacy filter (privacy/insist.py; docs/privacy.md).

The real app talks to a stand-in provider on the loopback, which keeps the exact
bytes of every call. Runs inside the image or the dev container with a throwaway
key and database:
    python3 -B -m unittest sage_is_ai.privacy.test_insist
"""

import asyncio
import json
import threading
import types
import unittest
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import sage_is_ai.config  # noqa: F401  (runs the migrations, so the tables exist)
from fastapi.testclient import TestClient

from sage_is_ai.main import app
from sage_is_ai.models.chats import ChatForm, Chats
from sage_is_ai.models.models import ModelForm, Models
from sage_is_ai.models.privacy import PrivacyMaps
from sage_is_ai.privacy import hooks, insist
from sage_is_ai.routers import ollama, openai
from sage_is_ai.utils.auth import get_admin_user, get_verified_user

NAME, EMAIL = "Ada Lovelace-Example", "ada@host.example"
SAY = f"Write to {NAME} at {EMAIL}."
KNOWN = [{"kind": "name", "value": NAME}]
INSIST = {"known": KNOWN, "require": True}
ON, OFF = {"connections": {"0": True}}, {"connections": {"0": False}}
CHAT = "/api/chat/completions"
LOOK = {"url": "http://tools.example", "specs": [{"name": "look", "parameters": {"properties": {"q": {}}}}]}


class Provider(BaseHTTPRequestHandler):
    """Answers as an OpenAI and an Ollama server; keeps what it was sent."""

    calls: list = []

    def do_GET(self):
        self._json({"data": [{"id": "big"}, {"id": "small"}, {"id": "remote", "pipeline": {"type": "pipe"}}], "version": "1",
                    "models": [{"model": "llama:latest", "name": "llama:latest"}]})

    def do_POST(self):
        raw = self.rfile.read(int(self.headers["Content-Length"]))
        self.calls.append((self.path, raw))
        body = json.loads(raw)
        said = str((body.get("messages") or [{}])[-1].get("content"))
        if self.path == "/embeddings":
            return self._json({"data": [{"embedding": [0.1]} for _ in body["input"]]})
        if self.path == "/api/chat":
            return self._json({"model": "llama", "message": {"role": "assistant", "content": said}, "done": True})
        if not body.get("stream"):
            return self._json({"choices": [{"message": {"role": "assistant", "content": said}}]})
        # Three characters a chunk: a stand-in never arrives whole.
        parts = [json.dumps({"choices": [{"index": 0, "delta": {"content": said[i:i + 3]}}]}) for i in range(0, len(said), 3)]
        self._send("text/event-stream", "".join(f"data: {part}\n\n" for part in [*parts, "[DONE]"]).encode())

    def _json(self, data):
        self._send("application/json", json.dumps(data).encode())

    def _send(self, kind, data):
        self.send_response(200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class InsistCase(unittest.TestCase):
    """The app on the stand-in provider, with the filter on; no tests of its own."""

    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.server.server_port}"
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)
        who = types.SimpleNamespace(id="u1", role="admin", name="Pat Admin", email="pat@box.example", info=None)
        app.dependency_overrides.update({get_verified_user: lambda: who, get_admin_user: lambda: who})
        cls.addClassCleanup(app.dependency_overrides.clear)

    def setUp(self):
        self.set(
            PRIVACY_CONFIG=ON, ENABLE_OPENAI_API=True, OPENAI_API_BASE_URLS=[self.url], OPENAI_API_KEYS=["k"],
            OPENAI_API_CONFIGS={}, ENABLE_OLLAMA_API=True, OLLAMA_BASE_URLS=[self.url], OLLAMA_API_CONFIGS={},
            TASK_MODEL="", TASK_MODEL_EXTERNAL="", ENABLE_EVALUATION_ARENA_MODELS=False,
            RAG_EMBEDDING_ENGINE="", RAG_OPENAI_API_BASE_URL="", RAG_OPENAI_API_KEY="",
        )
        self.client = TestClient(app)
        self.reload()

    def set(self, **values):
        for name, value in values.items():
            setattr(app.state.config, name, value)

    def reload(self):
        app.state.BASE_MODELS = None
        for provider in (openai, ollama):  # each keeps its list for a second
            asyncio.run(provider.get_all_models.cache.clear())
        self.assertEqual(self.client.get("/api/models?refresh=true").status_code, 200)
        Provider.calls.clear()

    def ask(self, privacy=None, model="big", path=CHAT, **more):
        body = {"model": model, "messages": [{"role": "user", "content": SAY}], "stream": False, **more}
        if privacy is not None:
            body["privacy"] = privacy
        return self.client.post(path, json=body)

    def sent(self):
        return b"\n".join(raw for _, raw in Provider.calls).decode()

    def refused(self, reply, status=409):
        """Refused, saying why, and nothing at all reached the provider."""
        self.assertEqual(reply.status_code, status, reply.text)
        self.assertIn("privacy", reply.json()["detail"])
        self.assertNotIn(NAME, reply.text)
        self.assertEqual(Provider.calls, [])

    def answered(self, reply, calls=1):
        """Answered with the real values, and the provider saw none of them."""
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertIn(SAY, self.text_of(reply))
        self.assertEqual(len(Provider.calls), calls)
        for real in (NAME, EMAIL):
            self.assertNotIn(real, self.sent())

    @staticmethod
    def text_of(reply):
        if "event-stream" not in reply.headers["content-type"]:
            return reply.json()["choices"][0]["message"]["content"]
        events = [json.loads(line[6:]) for line in reply.text.splitlines() if line.startswith("data: {")]
        return "".join(e["choices"][0]["delta"].get("content", "") for e in events if e.get("choices"))


class Require(InsistCase):
    def test_with_the_filter_on_the_call_goes_out_as_stand_ins(self):
        self.answered(self.ask(INSIST))
        self.answered(self.ask(INSIST, stream=True), calls=2)

    def test_each_off_switch_refuses_the_call(self):
        for config in (OFF, {"enabled": False}, {"default_external": False}, {"models": {"big": False}, **ON}):
            for stream in (False, True):
                with self.subTest(config=config, stream=stream):
                    self.set(PRIVACY_CONFIG=config)
                    self.refused(self.ask(INSIST, stream=stream))

    def test_a_local_connection_needs_the_filter_too(self):
        self.set(OPENAI_API_CONFIGS={"0": {"connection_type": "local"}}, PRIVACY_CONFIG={})
        self.reload()
        self.refused(self.ask(INSIST))
        self.refused(self.ask(INSIST, model="llama:latest"))
        self.set(PRIVACY_CONFIG={"connections": {"0": True, "ollama:0": True}})
        self.answered(self.ask(INSIST))
        self.answered(self.ask(INSIST, model="llama:latest"), calls=2)

    def test_a_filter_that_breaks_refuses_the_call(self):
        for broken in ("pseudonymize", "rules_from_config", "key"):
            with self.subTest(broken), mock.patch.object(hooks, broken, side_effect=RuntimeError(NAME)):
                self.refused(self.ask({**INSIST, "memory": True}))

    def test_a_model_s_own_prompt_is_filtered_or_nothing_leaves(self):
        """It joins after the messages were filtered, in each provider's own route."""
        self.set(PRIVACY_CONFIG={"connections": {"0": True, "ollama:0": True}})
        for base in ("big", "llama:latest"):
            agent = "agent-" + uuid.uuid4().hex[:8]
            Models.insert_new_model(ModelForm(id=agent, base_model_id=base, name="A", meta={}, params={"system": f"You serve {NAME}."}), "u1")
            self.reload()
            with self.subTest(base):
                self.answered(self.ask(INSIST, model=agent))
                self.assertIn("You serve", self.sent())
                Provider.calls.clear()
                with mock.patch.object(hooks, "outbound_system", hooks._fails_closed(mock.Mock(side_effect=RuntimeError))):
                    self.refused(self.ask(INSIST, model=agent))

    def test_a_pipe_function_is_refused_even_when_an_admin_filters_it(self):
        self.set(PRIVACY_CONFIG={"models": {"pipe": True}})
        app.state.MODELS["pipe"] = {"id": "pipe", "owned_by": "openai", "pipe": {"type": "pipe"}}
        with mock.patch("sage_is_ai.utils.chat.generate_function_chat_completion") as pipe:
            self.refused(self.ask(INSIST, model="pipe"))
        pipe.assert_not_called()

    def test_an_arena_s_pick_is_checked(self):
        arena = {"id": "arena", "owned_by": "arena", "info": {"meta": {"model_ids": ["small"]}}}
        for config, check in ((ON, self.answered), ({"models": {"small": False}, **ON}, self.refused)):
            for stream in (False, True):
                with self.subTest(config=config, stream=stream):
                    self.set(PRIVACY_CONFIG=config)
                    app.state.MODELS["arena"] = arena
                    Provider.calls.clear()
                    check(self.ask(INSIST, model="arena", stream=stream))

    def test_a_direct_model_cannot_call_itself_an_arena(self):
        self.set(ENABLE_DIRECT_CONNECTIONS=True, PRIVACY_CONFIG={})
        for kind in ("arena", "ollama"):
            with mock.patch("sage_is_ai.utils.chat.generate_direct_chat_completion") as direct:
                self.refused(self.ask(INSIST, model="mine", model_item={"id": "mine", "direct": True, "owned_by": kind}))
            direct.assert_not_called()


class SideCalls(InsistCase):
    """Every other call a request makes, before the answer and after it."""

    def test_the_tool_choosing_call_is_filtered(self):
        self.answered(self.ask(INSIST, tool_servers=[LOOK]), calls=2)

    def test_a_refused_side_call_stops_the_answer_too(self):
        self.set(TASK_MODEL_EXTERNAL="small", PRIVACY_CONFIG={"models": {"small": False}, **ON})
        self.refused(self.ask(INSIST, tool_servers=[LOOK]))
        self.refused(self.ask(INSIST, files=[{"type": "text", "content": "x"}]))

    def test_a_filter_that_breaks_in_a_side_call_stops_the_answer_too(self):
        real, broken = hooks.pseudonymize, []

        def once(*args):
            broken.append(1)
            if len(broken) == 1:
                raise RuntimeError
            return real(*args)

        with mock.patch.object(hooks, "pseudonymize", once):
            self.refused(self.ask(INSIST, tool_servers=[LOOK]))

    def chat(self):
        messages = {"m1": {"id": "m1", "role": "user", "content": SAY, "parentId": None},
                    "m2": {"id": "m2", "role": "assistant", "content": "", "parentId": "m1", "model": "big"}}
        made = Chats.insert_new_chat("u1", ChatForm(chat={"history": {"messages": messages, "currentId": "m2"}}))
        return {"chat_id": made.id, "id": "m2", "session_id": "s1",
                "background_tasks": {"title_generation": True, "tags_generation": True, "follow_up_generation": True}}

    def test_title_tags_and_follow_ups_are_filtered_or_the_call_is_refused_first(self):
        self.set(TASK_MODEL_EXTERNAL="small", ENABLE_TITLE_GENERATION=True, ENABLE_TAGS_GENERATION=True, ENABLE_FOLLOW_UP_GENERATION=True)
        self.answered(self.ask({**INSIST, "memory": True}, **self.chat()), calls=4)
        Provider.calls.clear()
        self.set(PRIVACY_CONFIG={"models": {"small": False}, **ON})
        self.refused(self.ask(INSIST, **self.chat()))

    def test_embedding_runs_on_the_box_or_not_at_all(self):
        files = {"files": [{"type": "collection", "id": "kb"}]}
        self.set(RAG_EMBEDDING_ENGINE="openai", RAG_OPENAI_API_BASE_URL=self.url, RAG_OPENAI_API_KEY="k", ENABLE_RETRIEVAL_QUERY_GENERATION=False)
        embed = mock.Mock(return_value=[[0.1]])
        with mock.patch.object(app.state, "EMBEDDING_FUNCTION", embed, create=True):
            self.refused(self.ask(INSIST, **files))
            self.refused(self.ask(INSIST, features={"memory": True}))
            embed.assert_not_called()
            self.assertEqual(self.ask({"known": KNOWN}, **files).status_code, 200)
            embed.assert_called_once()  # anyone else's search is as it was
            Provider.calls.clear()
            self.set(RAG_OPENAI_API_KEY="sprig-local")  # an engine this box started itself
            self.answered(self.ask(INSIST, **files))

    def test_reranking_follows_the_same_rule(self):
        cfg = types.SimpleNamespace(RAG_RERANKING_ENGINE="external", RAG_EXTERNAL_RERANKER_URL=self.url, RAG_EXTERNAL_RERANKER_API_KEY="k")
        request = types.SimpleNamespace(state=types.SimpleNamespace(privacy_asked=INSIST),
                                        app=types.SimpleNamespace(state=types.SimpleNamespace(config=cfg, RERANKING_FUNCTION="rank")))
        with self.assertRaises(insist.Refused):
            insist.reranking(request)
        cfg.RAG_EXTERNAL_RERANKER_API_KEY = "sprig-local"
        self.assertEqual(insist.reranking(request), "rank")
        cfg.RAG_EXTERNAL_RERANKER_URL = "https://rank.example/v1"  # the key alone proves nothing
        with self.assertRaises(insist.Refused):
            insist.reranking(request)

    def test_an_image_and_a_pipeline_are_refused(self):
        self.refused(self.ask(INSIST, features={"image_generation": True}))
        self.refused(self.ask(INSIST, model="remote"))
        agent = "agent-" + uuid.uuid4().hex[:8]
        Models.insert_new_model(ModelForm(id=agent, base_model_id="remote", name="A", meta={}, params={}), "u1")
        self.reload()
        self.refused(self.ask(INSIST, model=agent))
        app.state.MODELS["gate"] = {"id": "gate", "urlIdx": 0, "pipeline": {"type": "filter", "pipelines": ["*"], "priority": 0}}
        self.refused(self.ask(INSIST))


class Memory(InsistCase):
    def test_no_row_is_written_and_the_names_come_back(self):
        before = PrivacyMaps.count()
        for stream in (False, True):
            for more in ({"require": True}, {}):
                Provider.calls.clear()
                self.answered(self.ask({"known": KNOWN, "memory": True, **more}, stream=stream))
        self.assertEqual(PrivacyMaps.count(), before)

    def test_a_second_round_still_gives_back_the_first_round_s_names(self):
        """A tool round sends the first call's stand-ins again, in place of the text."""
        request = types.SimpleNamespace(app=app, state=types.SimpleNamespace(privacy_memory=True))
        form = {"metadata": {"privacy": {"known": KNOWN}}, "messages": [{"role": "user", "content": SAY}]}
        hooks.outbound(request, form)
        first = form["messages"][0]["content"]
        hooks.outbound(request, form)
        self.assertEqual(form["messages"][0]["content"], first)
        self.assertEqual(hooks.reverse_text(first, hooks.table_for(request)), SAY)


class TheField(InsistCase):
    def test_what_cannot_be_read_is_refused_even_with_the_filter_on(self):
        for bad in ("require", ["require"], {"requires": True}, {"known": KNOWN, "Require": True},
                    {"require": "yes"}, {"require": 1}, {"require": None}, {"memory": "yes"},
                    {"require": True, "known": NAME}, {"require": True, "known": [NAME]}, {"require": True, "known": None},
                    {"memory": True, "known": [{"name": NAME}]}, {"require": True, "known": [{"value": " A "}]}):
            with self.subTest(bad):
                self.refused(self.ask(bad), 400)

    def test_false_asks_for_nothing(self):
        self.set(PRIVACY_CONFIG=OFF)
        self.assertEqual(self.ask({"require": False, "memory": False}).status_code, 200)

    def test_a_route_past_the_filter_refuses_and_forwards_nothing(self):
        for path in ("/openai/chat/completions", "/openai/responses", "/ollama/api/chat", "/ollama/api/generate",
                     "/ollama/v1/chat/completions", "/ollama/api/embed", "/api/embeddings", "/api/v1/tasks/title/completions",
                     "/api/v1/tasks/moa/completions", "/api/v1/images/generations", "/api/v1/audio/speech", "/api/chat/completed"):
            for asks in ({"require": True}, {"memory": True}, {"requires": True}, "require"):
                with self.subTest(path, asks=asks):
                    self.refused(self.ask(asks, path=path))

    def test_without_the_new_keys_every_request_is_the_one_sent_before(self):
        """The bytes 3.5.4 sent, filter on and off, on the chat route and the raw ones."""
        plain = '{"model": "big", "messages": [{"role": "user", "content": "%s"}], "stream": false%s}'
        cases = (
            (ON, CHAT, None, plain % (f"Write to {NAME} at pfdd4b105@example.invalid.", "")),
            (ON, CHAT, {"known": KNOWN}, plain % ("Write to Hoffmann at pfdd4b105@example.invalid.", "")),
            (OFF, CHAT, {"known": KNOWN}, plain % (SAY, "")),
            (ON, "/openai/chat/completions", None, plain % (SAY, "")),
            (ON, "/openai/chat/completions", {"known": KNOWN}, plain % (SAY, ', "privacy": ' + json.dumps({"known": KNOWN}))),
        )
        for config, path, privacy, bytes_sent in cases:
            with self.subTest(path, privacy=privacy):
                self.set(PRIVACY_CONFIG=config)
                Provider.calls.clear()
                self.assertEqual(self.ask(privacy, path=path).status_code, 200)
                self.assertEqual(self.sent(), bytes_sent)
        Provider.calls.clear()
        self.assertEqual(self.ask(model="llama:latest").status_code, 200)
        self.assertIn(NAME, self.sent())


if __name__ == "__main__":
    unittest.main()
