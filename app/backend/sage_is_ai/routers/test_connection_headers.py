"""An admin's headers on every model connection (utils/connection_headers.py).

A stand-in provider on this machine records what it receives. No real provider is called:
the one test that names opencode.ai goes through the stand-in as its proxy. Runs inside
the image or the dev container with a throwaway key and database, and needs no network:
    python3 -B -m unittest sage_is_ai.routers.test_connection_headers
"""

import asyncio
import io
import json
import logging
import threading
import types
import unittest
from contextlib import redirect_stdout
from http.server import ThreadingHTTPServer
from unittest import mock

import sage_is_ai.config  # noqa: F401  (runs the migrations, so the tables exist)
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from sage_is_ai.pages import connection_panel
from sage_is_ai.rootstock.tests.security import _mock_provider
from sage_is_ai.routers import configs, ollama, openai, pipelines
from sage_is_ai.routers.test_embed import SAY, EmbedCase
from sage_is_ai.utils import audit, connection_headers as rules, logger
from sage_is_ai.utils.auth import get_admin_user, get_verified_user

SECRET = "hush-7f3a-hush"
TEAM = {"name": "X-Team", "value": "research"}
TALK = {"name": "X-Talk", "value": "{conversation}"}
HUSH = {"name": "X-Hush", "value": SECRET, "secret": True}


class Provider(_mock_provider.Handler):
    """The security tests' mock, with an Ollama's lists, and usable as a proxy."""

    def _here(self):
        self.path = self.path.removeprefix("http://opencode.ai/zen")

    def do_GET(self):
        self._here()
        lists = {"/api/tags": {"models": [{"model": "m:latest", "name": "m:latest"}]},
                 "/api/ps": {"models": []}, "/api/version": {"version": "0.1.0"}}
        if self.path in lists:
            self._record(None)
            return self._json(200, lists[self.path])
        super().do_GET()

    def do_POST(self):
        self._here()
        super().do_POST()


def got(name, seen=None):
    """What each recorded request carried under this header, in any letter case."""
    seen = _mock_provider.SEEN if seen is None else seen
    return [{k.lower(): v for k, v in q["headers"].items()}.get(name.lower()) for q in seen]


class Case(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.root = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self):
        super().setUp()
        _mock_provider.SEEN.clear()
        self.admin = types.SimpleNamespace(id="person-1", role="admin", name="Ada Example", email="ada@example.com")
        self.box = FastAPI()
        for prefix, module in {"openai": openai, "ollama": ollama, "configs": configs, "pipelines": pipelines}.items():
            self.box.include_router(module.router, prefix=f"/{prefix}")
        for gate in (get_verified_user, get_admin_user):
            self.box.dependency_overrides[gate] = lambda: self.admin
        self.config = self.box.state.config = types.SimpleNamespace(
            ENABLE_OPENAI_API=True, OPENAI_API_BASE_URLS=[f"{self.root}/v1"], OPENAI_API_KEYS=["k"], OPENAI_API_CONFIGS={},
            ENABLE_OLLAMA_API=True, OLLAMA_BASE_URLS=[self.root], OLLAMA_API_CONFIGS={},
        )
        self.http = TestClient(self.box)

    def headers(self, *headers):
        self.config.OPENAI_API_CONFIGS = {"0": {"headers": list(headers)}}
        self.config.OLLAMA_API_CONFIGS = {"0": {"headers": list(headers)}}

    def say(self, chat=None, path="/openai/chat/completions", **extra):
        body = {"model": "mock-echo", "messages": [{"role": "user", "content": "hi"}], "stream": False, **extra}
        if chat:
            body["metadata"] = {"chat_id": chat}
        return self.http.post(path, json=body)

    def save(self, kind="openai", urls=None, **configs):
        urls = urls or ([f"{self.root}/v1"] if kind == "openai" else [self.root])
        body = {
            "openai": {"ENABLE_OPENAI_API": True, "OPENAI_API_BASE_URLS": urls, "OPENAI_API_KEYS": ["k"] * len(urls)},
            "ollama": {"ENABLE_OLLAMA_API": True, "OLLAMA_BASE_URLS": urls},
        }[kind]
        given = {k.lstrip("_"): v for k, v in configs.items()}
        return self.http.post(f"/{kind}/config/update", json={**body, f"{kind.upper()}_API_CONFIGS": given})


class WhatTheProviderReceives(Case):
    def test_one_value_for_one_chat_and_another_for_the_next(self):
        self.headers(TEAM, TALK)
        for chat in ("chat-1", "chat-1", "chat-2", None, "local"):
            self.assertEqual(self.say(chat).status_code, 200)
        seen = [q for q in _mock_provider.SEEN if q["path"] == "/v1/chat/completions"]
        one, again, two, none, temporary = got("X-Talk", seen)
        self.assertEqual((one, none, temporary), (again, None, None))
        self.assertNotEqual(one, two)
        self.assertRegex(one, r"^[0-9a-f]{32}$")
        self.assertEqual(set(got("X-Team")), {"research"})
        sent = json.dumps(_mock_provider.SEEN)
        for never in ("chat-1", "chat-2", self.admin.id, self.admin.name, self.admin.email, "{conversation}"):
            self.assertNotIn(never, sent)

    def test_every_call_through_a_connection_carries_them(self):
        self.headers(TEAM, HUSH, TALK)
        messages = [{"role": "user", "content": "hi"}]
        calls = [
            ("GET", "/openai/models", None), ("GET", "/openai/models/0", None),
            ("POST", "/openai/chat/completions", {"model": "mock-echo", "messages": messages, "metadata": {"chat_id": "c"}}),
            ("POST", "/openai/responses", {"model": "mock-echo"}),
            ("GET", "/ollama/api/tags", None), ("GET", "/ollama/api/tags/0", None), ("GET", "/ollama/api/ps", None),
            ("GET", "/ollama/api/version", None), ("GET", "/ollama/api/version/0", None),
            ("POST", "/ollama/api/chat", {"model": "m", "messages": messages, "stream": False, "metadata": {"chat_id": "c"}}),
            ("POST", "/ollama/v1/chat/completions", {"model": "m", "messages": messages, "metadata": {"chat_id": "c"}}),
            ("POST", "/ollama/v1/completions", {"model": "m", "prompt": "hi"}),
            ("POST", "/ollama/api/generate", {"model": "m", "prompt": "hi", "stream": False}),
            ("POST", "/ollama/api/embed", {"model": "m", "input": "hi"}),
            ("POST", "/ollama/api/embeddings", {"model": "m", "prompt": "hi"}),
            ("POST", "/ollama/api/show", {"model": "m:latest"}), ("POST", "/ollama/api/pull", {"model": "m"}),
            ("POST", "/ollama/api/create", {"model": "m"}), ("POST", "/ollama/api/unload", {"model": "m"}),
            ("DELETE", "/ollama/api/push/0", {"model": "m"}), ("DELETE", "/ollama/api/delete/0", {"model": "m"}),
            ("POST", "/ollama/api/copy/0", {"source": "m", "destination": "n"}),
            ("GET", "/pipelines/?urlIdx=0", None), ("GET", "/pipelines/p/valves?urlIdx=0", None),
            ("POST", "/pipelines/add", {"url": "u", "urlIdx": 0}),
        ]
        for method, path, body in calls:
            with self.subTest(path):
                _mock_provider.SEEN.clear()
                answer = self.http.request(method, path, json=body)
                self.assertEqual(answer.status_code, 200, answer.text)
                self.assertTrue(_mock_provider.SEEN, "nothing reached the provider")
                self.assertEqual((set(got("X-Team")), set(got("X-Hush"))), ({"research"}, {SECRET}))
                self.assertEqual(got("X-Talk")[-1] is not None, "metadata" in (body or {}))

    def test_embeddings_keep_the_chat_and_the_person_here(self):
        self.headers(TEAM, TALK)
        request = types.SimpleNamespace(app=self.box, state=types.SimpleNamespace())
        form = {"model": "mock-echo", "input": "hi", "metadata": {"chat_id": "chat-1", "user_id": "person-1"}}
        asyncio.run(openai.embeddings(request, form, self.admin))
        [sent] = [q for q in _mock_provider.SEEN if q["path"] == "/v1/embeddings"]
        self.assertEqual(sent["body"], {"model": "mock-echo", "input": "hi"})
        self.assertEqual(got("X-Talk", [sent]), [rules.conversation({"chat_id": "chat-1"})])

    def test_a_pipeline_s_filter_gets_the_chat_s_value(self):
        self.headers(TALK)
        request = types.SimpleNamespace(app=self.box, state=types.SimpleNamespace())
        models = {"m": {"id": "m", "urlIdx": 0, "pipeline": {"type": "pipe"}}}
        payload = {"model": "m", "metadata": {"chat_id": "chat-1"}}
        asyncio.run(pipelines.process_pipeline_inlet_filter(request, dict(payload), self.admin, models))
        asyncio.run(pipelines.process_pipeline_outlet_filter(request, {"model": "m", "chat_id": "chat-1"}, self.admin, models))
        self.assertEqual(got("X-Talk"), [rules.conversation({"chat_id": "chat-1"})] * 2)

    def test_opencode_gets_its_session_by_itself(self):
        self.config.OPENAI_API_BASE_URLS = ["http://opencode.ai/zen/v1"]
        with mock.patch.dict("os.environ", {"http_proxy": self.root, "HTTP_PROXY": self.root}):
            for chat in ("chat-1", "chat-1", "chat-2", None):
                self.assertEqual(self.say(chat).status_code, 200)
        one, again, two, none = got("x-opencode-session", [q for q in _mock_provider.SEEN if q["method"] == "POST"])
        self.assertEqual((one, none), (again, None))
        self.assertNotEqual(one, two)
        self.assertRegex(one, r"^[0-9a-f]{32}$")

    def test_settings_saved_before_headers_existed_send_what_they_did(self):
        self.config.OPENAI_API_CONFIGS = {f"{self.root}/v1": {"enable": True, "tags": []}}  # by URL, as old boxes keep it
        self.assertEqual(self.say("chat-1").status_code, 200)
        self.assertEqual(self.save(_0={"enable": True, "prefix_id": "a"}).status_code, 200)
        self.assertEqual(self.config.OPENAI_API_CONFIGS, {"0": {"enable": True, "prefix_id": "a"}})
        sent = {name.lower() for q in _mock_provider.SEEN for name in q["headers"]}
        self.assertLessEqual(sent, {"host", "accept", "accept-encoding", "user-agent", "connection", "content-type", "content-length", "authorization"})


class TheEmbeddedChat(Case, EmbedCase):
    def test_a_site_s_conversation_has_a_value_of_its_own(self):
        config = self.app.state.config
        vars(config).update(vars(self.config), ENABLE_OLLAMA_API=False, OPENAI_API_CONFIGS={"0": {"model_ids": ["base-model"], "headers": [TALK]}})

        async def no_pipeline(request, form, user, metadata, model):
            return form, metadata, []

        with (mock.patch("sage_is_ai.utils.middleware.process_chat_payload", no_pipeline),
              mock.patch("sage_is_ai.utils.chat.is_restricted", return_value=False)):
            for conversation in ("c_1", "c_1", "c_2"):
                reply = self.client.post("/api/embed/v1/turn", json={**SAY, "conversation": conversation}, headers=self.ticket())
                self.assertEqual(reply.status_code, 200, reply.text)
        one, again, two = got("X-Talk", [q for q in _mock_provider.SEEN if q["method"] == "POST"])
        self.assertRegex(one, r"^[0-9a-f]{32}$")
        self.assertEqual(one, again)
        self.assertNotEqual(one, two)
        self.assertNotIn("c_1", json.dumps(_mock_provider.SEEN))


class OneRule(unittest.TestCase):
    TALK = {"chat_id": "chat-1"}

    def test_a_provider_is_known_by_its_host(self):
        for url, name, there in (
            ("https://opencode.ai/zen/v1", "x-opencode-session", True), ("https://OpenCode.ai./zen/go/v1", "x-opencode-session", True),
            ("https://api.opencode.ai/v1", "x-opencode-session", True), ("https://opencode.ai.example.com/v1", "x-opencode-session", False),
            ("https://example.com/opencode.ai/v1", "x-opencode-session", False), ("https://notopencode.ai/v1", "x-opencode-session", False),
            ("https://opencode.ai@example.com/v1", "x-opencode-session", False), ("https://openrouter.ai/api/v1", "HTTP-Referer", True),
            ("https://example.com/?to=openrouter.ai", "HTTP-Referer", False), ("http://[bad/v1", "HTTP-Referer", False),
        ):
            with self.subTest(url):
                self.assertEqual(name in rules.connection_headers(url, metadata=self.TALK), there)

    def test_the_admin_s_header_wins_in_any_letter_case(self):
        own = [{"name": "X-OPENCODE-SESSION", "value": "mine"}, {"name": "x-title", "value": "Ours"}]
        sent = rules.connection_headers("https://opencode.ai/v1", {"headers": own}, metadata=self.TALK)
        self.assertEqual([(k, v) for k, v in sent.items() if "session" in k.lower()], [("X-OPENCODE-SESSION", "mine")])
        self.assertEqual(rules.connection_headers("https://openrouter.ai/v1", {"headers": own})["X-Title"], "Ours")

    def test_a_forbidden_header_already_saved_is_never_sent(self):
        saved = [{"name": n, "value": "v"} for n in ("AUTHORIZATION", "host", "Content-length", "cookie", "Authorization ", "A\r\nB", "")]
        saved += [{"name": "X-A", "value": "a\r\nHost: b"}, {"name": "X-B", "value": None}, "text", {**HUSH, "value": SECRET + "\n"}, TEAM]
        with self.assertLogs(rules.log, "WARNING") as logged:
            sent = rules.connection_headers("https://example.com", {"headers": saved}, key="k")
        self.assertEqual(dict(sent), {"Authorization": "Bearer k", "X-Team": "research"})
        self.assertNotIn(SECRET, str(logged.output))
        self.assertEqual(dict(rules.connection_headers("https://example.com", {"headers": "text"})), {})

    def test_each_kind_of_conversation_has_its_own_value(self):
        talks = [{"chat_id": "1"}, {"space_id": "1"}, {"embed": {"site": "s", "conversation": "1"}}, {"embed": {"site": "t", "conversation": "1"}}]
        self.assertEqual(len({rules.conversation(t) for t in talks}), 4)
        for none in (None, {}, {"chat_id": None}, {"chat_id": "local"}, {"embed": "text"}, "text"):
            self.assertIsNone(rules.conversation(none))

    def test_no_router_builds_them_a_second_time(self):
        for module in (openai, ollama, pipelines):
            text = open(module.__file__).read()
            for own in ("X-Sage-User", "HTTP-Referer", "X-Title", "openrouter.ai", "opencode.ai"):
                self.assertNotIn(own, text, module.__name__)


class Saving(Case):
    def test_what_is_refused_and_why(self):
        for name, value, says in (
            ("Authorization", "v", "AI-UI sets it itself"), ("HOST", "v", "AI-UI sets it itself"), ("content-length", "v", "AI-UI sets it itself"),
            (" Cookie ", "v", "AI-UI sets it itself"), ("X-A\nB", "v", "line break"), ("X-A", SECRET + "\r\nHost: x", "line break"),
            ("X A", "v", "can't be a header's name"), ("X-A", "", "needs a value"), ("", "v", "needs a name"),
            ("X-A", "café", "plain letters"), ("X-A", "{chat}", "in braces"),
        ):
            for kind in ("openai", "ollama"):
                with self.subTest(name=name, value=value, kind=kind):
                    answer = self.save(kind, _0={"headers": [{"name": name, "value": value}]})
                    self.assertEqual(answer.status_code, 400)
                    self.assertIn(says, answer.json()["detail"])
                    self.assertNotIn(SECRET, answer.text)
        self.assertEqual((self.config.OPENAI_API_CONFIGS, self.config.OLLAMA_API_CONFIGS), ({}, {}))
        self.assertIn("twice", self.save(_0={"headers": [TEAM, {**TEAM, "name": "x-team"}]}).json()["detail"])
        self.assertEqual(self.save(_0={"headers": "text"}).status_code, 400)

    def test_a_secret_never_comes_back_and_a_second_save_keeps_it(self):
        for kind in ("openai", "ollama"):
            with self.subTest(kind):
                stored = lambda: getattr(self.config, f"{kind.upper()}_API_CONFIGS")["0"]["headers"]  # noqa: E731
                saved = self.save(kind, _0={"headers": [HUSH, TEAM]})
                shown = self.http.get(f"/{kind}/config")
                self.assertNotIn(SECRET, saved.text + shown.text)
                self.assertEqual(stored(), [HUSH, {**TEAM, "secret": False}])
                form = shown.json()[f"{kind.upper()}_API_CONFIGS"]["0"]
                self.assertEqual(self.save(kind, _0=form).status_code, 200)
                self.assertEqual(stored(), [HUSH, {**TEAM, "secret": False}])
                form["headers"][0]["value"] = "new"
                self.save(kind, _0=form)
                self.assertEqual(stored()[0], {**HUSH, "value": "new"})

    def test_a_secret_follows_its_connection_and_never_another_address(self):
        root = f"{self.root}/v1"
        self.save(urls=[root, root], _0={"headers": [TEAM]}, _1={"headers": [HUSH]})
        form = self.http.get("/openai/config").json()["OPENAI_API_CONFIGS"]["1"]
        self.assertEqual(self.save(urls=[root], _0=form).status_code, 200)  # the first was deleted
        self.assertEqual(self.config.OPENAI_API_CONFIGS["0"]["headers"], [HUSH])
        elsewhere = root.replace("127.0.0.1", "localhost")
        moved = self.save(urls=[elsewhere], _0=form)
        self.assertEqual((moved.status_code, "again" in moved.json()["detail"]), (400, True))
        shown = self.save(_0={"headers": [{**form["headers"][0], "secret": False}]})
        self.assertEqual(shown.status_code, 400)  # no longer secret: it would be shown
        for kind, path in (("openai", root), ("ollama", self.root)):
            asked = self.http.post(f"/{kind}/verify", json={"url": path.replace("127.0.0.1", "localhost"), "key": "k", "config": form})
            self.assertEqual(asked.status_code, 400)
        self.assertNotIn(SECRET, got("X-Hush"))
        asked = self.http.post("/openai/verify", json={"url": root, "key": "k", "config": form})
        self.assertEqual((asked.status_code, got("X-Hush")), (200, [SECRET]))

    def test_the_setup_page_keeps_them_and_leaves_a_secret_at_home(self):
        self.save(_0={"headers": [HUSH]})
        request = types.SimpleNamespace(app=self.box, state=types.SimpleNamespace())
        with mock.patch.object(connection_panel, "render_connection", lambda _request, message="": message):
            for url, says in ((f"{self.root}/v1", "saved"), (f"{self.root}/v1".replace("127.0.0.1", "localhost"), "again")):
                self.assertIn(says, asyncio.run(connection_panel.verify_and_save(request, self.admin, "openai", {"url": url})))
        self.assertEqual(self.config.OPENAI_API_CONFIGS["0"]["headers"], [HUSH])
        self.assertEqual(self.config.OPENAI_API_BASE_URLS, [f"{self.root}/v1"])

    def test_an_exported_file_holds_no_secret_and_reads_back_in(self):
        self.save(_0={"headers": [HUSH]})
        whole = {"openai": {"api_configs": self.config.OPENAI_API_CONFIGS}, "ui": {"a": 1}}
        kept = []
        with mock.patch.object(configs, "get_config", lambda: whole), mock.patch.object(configs, "save_config", kept.append):
            file = self.http.get("/configs/export")
            self.assertNotIn(SECRET, file.text)
            back = self.http.post("/configs/import", json={"config": file.json()})
            self.assertEqual(back.status_code, 200, back.text)
            self.assertNotIn(SECRET, back.text)
            self.assertEqual(kept[0]["openai"]["api_configs"]["0"]["headers"], [HUSH])
            self.config.OPENAI_API_CONFIGS = {}  # another box, which never knew it
            self.assertEqual(self.http.post("/configs/import", json={"config": file.json()}).status_code, 400)


class Logs(Case):
    def test_a_failed_call_logs_no_secret_and_no_key(self):
        self.config.OPENAI_API_KEYS = ["key-" + SECRET]
        self.headers(HUSH)
        self.config.OPENAI_API_CONFIGS["0"]["model_ids"] = ["mock-echo"]
        self.config.OPENAI_API_BASE_URLS = self.config.OLLAMA_BASE_URLS = ["http://127.0.0.1:9"]
        root, out = logging.getLogger(), io.StringIO()
        before = root.handlers[:], root.level
        try:
            with redirect_stdout(out), self.assertRaises(HTTPException):
                logger.start_logger()
                request = types.SimpleNamespace(app=self.box, state=types.SimpleNamespace())
                self.http.get("/ollama/api/tags/0")
                form = {"model": "mock-echo", "messages": [{"role": "user", "content": "hi"}]}
                asyncio.run(openai.generate_chat_completion(request, form, self.admin))
        finally:
            root.handlers[:], root.level = before
            logger.logger.remove()
        self.assertIn("Traceback", out.getvalue())
        self.assertNotIn(SECRET, out.getvalue())

    def test_a_changed_setting_is_logged_by_name(self):
        with self.assertLogs(sage_is_ai.config.log, "INFO") as logged:
            setting = types.SimpleNamespace(env_name="OPENAI_API_CONFIGS", config_path="openai.api_configs", value=None)
            with mock.patch.object(sage_is_ai.config, "get_config_value", return_value={"0": {"headers": [HUSH]}}):
                sage_is_ai.config.PersistentConfig.update(setting)
        self.assertNotIn(SECRET, str(logged.output))
        self.assertIn("OPENAI_API_CONFIGS", str(logged.output))

    def test_the_audit_log_keeps_no_body_of_a_connection_s_form(self):
        for path in ("/openai/config/update", "/openai/verify", "/ollama/config/update", "/ollama/verify", "/api/v1/configs/import"):
            self.assertTrue(path.startswith(audit.NO_BODY_PATHS), path)


if __name__ == "__main__":
    unittest.main()
