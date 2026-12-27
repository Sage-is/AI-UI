"""A slow disk, embedder or server holds up only the person who waits for it.

A stand-in sleeps where a storage provider, an embedder, the vector store or another
server would. A second request must be answered while it sleeps: on the event loop it
would wait, and so would every page and the health check. Runs inside the image:
    python3 -B -m unittest sage_is_ai.routers.test_steady_loop
"""

import asyncio
import tempfile
import threading
import time
import types
import unittest
import uuid
from unittest import mock

import sage_is_ai.config  # noqa: F401  (runs the migrations, so the tables exist)
import httpx
from fastapi import FastAPI

from sage_is_ai.models.files import FileForm, Files
from sage_is_ai.models.knowledge import KnowledgeForm, Knowledges
from sage_is_ai.models.memories import Memories
from sage_is_ai.pages import router as pages
from sage_is_ai.pages.auth import require_page_user
from sage_is_ai.retrieval.vector import factory
from sage_is_ai.routers import audio, auths, files, images, knowledge, memories, ollama, openai, retrieval
from sage_is_ai.utils import plugin, webhook
from sage_is_ai.utils.auth import get_admin_user, get_verified_user
from sage_is_ai.utils.pools import INDEX_POOL


class Slow:
    """Sleeps until it is woken, 3 s at most, then answers. On the event loop nobody
    can wake it. `asleep` says whether somebody is waiting for it now."""

    def __init__(self, answer=None, nap=3):
        self.answer, self.nap, self.asleep, self.calls = answer, nap, False, 0
        self.woken = threading.Event()

    def __call__(self, *args, **kwargs):
        self.calls += 1
        self.asleep = True
        self.woken.wait(self.nap)
        self.asleep = False
        return self.answer


class Case(unittest.TestCase):
    def setUp(self):
        self.user = types.SimpleNamespace(
            id=f"u-{uuid.uuid4()}", role="admin", name="N", email="n@example.com",
            profile_image_url="", settings=None, info=None,
        )
        self.app = FastAPI()
        for prefix, module in {"files": files, "memories": memories, "knowledge": knowledge, "audio": audio,
                               "images": images, "ollama": ollama, "openai": openai, "auths": auths}.items():
            self.app.include_router(module.router, prefix=f"/{prefix}")
        self.app.include_router(pages.router, prefix="/pages")
        self.app.add_api_route("/ping", self.ping)
        for gate in (get_verified_user, get_admin_user, require_page_user):
            self.app.dependency_overrides[gate] = lambda: self.user
        self.store = mock.Mock()
        self.app.state.EMBEDDING_FUNCTION = lambda text, prefix=None, user=None: [float(len(text))]
        self.config = self.app.state.config = types.SimpleNamespace(
            ALLOWED_FILE_EXTENSIONS=[], BYPASS_EMBEDDING_AND_RETRIEVAL=False, AI_PARSE_ENABLED=False,
            TTS_ENGINE="openai", TTS_OPENAI_API_BASE_URL="http://tts", JWT_EXPIRES_IN="1h", USER_PERMISSIONS={},
            ENABLE_OLLAMA_API=True, OLLAMA_BASE_URLS=["http://ollama"], OLLAMA_API_CONFIGS={},
            OPENAI_API_BASE_URLS=["https://api.openai.com/v1"], OPENAI_API_KEYS=["k"], OPENAI_API_CONFIGS={},
            IMAGE_SIZE="512x512", IMAGE_STEPS=None, IMAGE_GENERATION_ENGINE="openai", IMAGE_GENERATION_MODEL="",
            IMAGES_OPENAI_API_KEY="", IMAGES_OPENAI_API_BASE_URL="http://images",
        )
        self.patch(factory, "VECTOR_DB_CLIENT", self.store)

    async def ping(self):
        return "pong"

    def patch(self, target, name, value):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)
        return value

    def client(self):
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test")

    def send(self, *requests):
        """Send them one right after the other, in this order; their answers."""

        async def run():
            async with self.client() as client:
                jobs = []
                for method, path, kwargs in requests:
                    jobs.append(asyncio.create_task(client.request(method, path, **kwargs)))
                    await asyncio.sleep(0.02)
                return await asyncio.gather(*jobs)

        return asyncio.run(run())

    def stays_free(self, slow, method, path, status=200, **kwargs):
        """Another request is answered while `slow` sleeps for this one."""

        slow.woken.clear()

        async def run():
            async with self.client() as client:
                job = asyncio.create_task(client.request(method, path, **kwargs))
                while not (slow.asleep or job.done()):
                    await asyncio.sleep(0.002)
                self.assertEqual((await client.get("/ping")).json(), "pong")
                free = slow.asleep
                slow.woken.set()
                return free, await job

        free, answer = asyncio.run(run())
        self.assertEqual((slow.calls > 0, free, answer.status_code), (True, True, status), f"{method} {path} {answer.text[:200]}")
        return answer

    def file(self, **data):
        form = FileForm(id=str(uuid.uuid4()), filename="notes.txt", path="x", hash="before", data=data, meta={"name": "notes.txt"})
        return Files.insert_new_file(self.user.id, form)

    def base(self):
        return Knowledges.insert_new_knowledge(self.user.id, KnowledgeForm(name="Base", description="", access_control={}))


class StoredFiles(Case):
    def slow_storage(self, **answers):
        slow = {name: Slow(answer) for name, answer in answers.items()}
        self.patch(files, "Storage", types.SimpleNamespace(**slow))
        return next(iter(slow.values()))

    def test_an_upload(self):
        slow = self.slow_storage(upload_file=(b"hello", "/data/x"))
        got = self.stays_free(slow, "POST", "/files/?process=false", files={"file": ("a.txt", b"hello", "text/plain")})
        self.assertEqual((got.json()["filename"], got.json()["meta"]["size"]), ("a.txt", 5))

    def test_reading_one_back_by_each_route(self):
        with tempfile.NamedTemporaryFile(suffix=".txt") as stored:
            stored.write(b"the words")
            stored.flush()
            slow = self.slow_storage(get_file=stored.name)
            self.patch(files, "Users", mock.Mock(get_user_by_id=lambda i: self.user))
            id = self.file().id
            for path in ("content", "content/html", "content/notes.txt"):
                self.assertEqual(self.stays_free(slow, "GET", f"/files/{id}/{path}").text, "the words")

    def test_deleting_one_or_all(self):
        slow = self.slow_storage(delete_file=None)
        id = self.file().id
        self.assertEqual(self.stays_free(slow, "DELETE", f"/files/{id}").json(), {"message": "File deleted successfully"})
        self.assertIsNone(Files.get_file_by_id(id))
        self.stays_free(self.slow_storage(delete_all_files=None), "DELETE", "/files/all")

    def test_saving_an_edit(self):
        slow = self.store.delete_collection = Slow()
        self.patch(retrieval, "save_docs_to_vector_db", mock.Mock(return_value=True))
        path = f"/files/{self.file(content='old').id}/data/content/update"
        self.assertEqual(self.stays_free(slow, "POST", path, json={"content": "new"}).json(), {"content": "new"})

    def test_two_quick_edits_leave_one_text_in_both_places(self):
        naps = iter([0.2, 0.0])
        self.store.delete_collection = lambda **k: time.sleep(next(naps))
        index = []

        def save(request, docs, wanted, **_):
            if not wanted():  # as the real one asks before it saves each batch
                raise ValueError("changed")
            index.append("".join(doc.page_content for doc in docs))
            return True

        self.patch(retrieval, "save_docs_to_vector_db", save)
        id = self.file(content="old").id
        self.send(*[("POST", f"/files/{id}/data/content/update", {"json": {"content": c}}) for c in ("first", "second")])
        # Whichever the server took last: the index was given the text the file kept.
        kept = Files.get_file_by_id(id).data["content"]
        self.assertIn(kept, ("first", "second"))
        self.assertEqual(index[-1], kept)


class KnowledgeBases(Case):
    def test_reset_and_delete(self):
        slow = self.store.delete_collection = Slow()
        id = self.base().id
        self.assertEqual(self.stays_free(slow, "POST", f"/knowledge/{id}/reset").json()["data"], {"file_ids": []})
        self.assertIs(self.stays_free(slow, "DELETE", f"/knowledge/{id}/delete").json(), True)
        self.assertIsNone(Knowledges.get_knowledge_by_id(id))

    def test_indexing_a_file_again(self):
        slow = self.store.delete = Slow()
        self.patch(knowledge, "process_file", mock.AsyncMock())
        self.stays_free(slow, "POST", f"/knowledge/{self.base().id}/file/update", json={"file_id": self.file().id})


class MemoriesIndex(Case):
    def setUp(self):
        super().setUp()
        self.rows = {}
        self.store.upsert = lambda collection_name, items: self.rows.update({i["id"]: i for i in items})
        self.store.delete = lambda collection_name, ids: [self.rows.pop(i) for i in ids]
        self.store.delete_collection = lambda name: self.rows.clear()

    def add(self, text):
        return Memories.insert_new_memory(self.user.id, text)

    def embedder(self, slow):
        self.app.state.EMBEDDING_FUNCTION = slow
        return slow

    def test_every_route_that_embeds(self):
        self.store.search = mock.Mock(return_value={"documents": [["tea"]]})
        slow, memory = self.embedder(Slow([1.0])), self.add("tea")
        self.assertEqual(self.stays_free(slow, "GET", "/memories/ef").json(), {"result": [1.0]})
        self.assertEqual(self.stays_free(slow, "POST", "/memories/query", json={"content": "x"}).json(), {"documents": [["tea"]]})
        added = self.stays_free(slow, "POST", "/memories/add", json={"content": "milk"}).json()
        self.assertEqual(self.rows[added["id"]]["metadata"], {"created_at": added["created_at"]})
        self.stays_free(slow, "POST", f"/memories/{memory.id}/update", json={"content": "coffee"})
        self.assertEqual((self.rows[memory.id]["text"], set(self.rows[memory.id]["metadata"])), ("coffee", {"created_at", "updated_at"}))
        self.rows.clear()
        self.assertIs(self.stays_free(slow, "POST", "/memories/reset").json(), True)
        self.assertEqual(sorted(r["text"] for r in self.rows.values()), ["coffee", "milk"])

    def test_every_route_that_deletes(self):
        memory = self.add("tea")
        slow = self.store.delete = Slow()
        self.assertIs(self.stays_free(slow, "DELETE", f"/memories/{memory.id}").json(), True)
        slow = self.store.delete_collection = Slow()
        self.assertIs(self.stays_free(slow, "DELETE", "/memories/delete/user").json(), True)

    def test_two_quick_edits_leave_the_same_words_in_both_places(self):
        naps = {"first": 0.2, "second": 0.0}
        self.embedder(lambda text, user=None: time.sleep(naps[text]) or [1.0])
        id = self.add("old").id
        self.send(*[("POST", f"/memories/{id}/update", {"json": {"content": c}}) for c in naps])
        # Whichever the server took last: the index must hold the words the database kept.
        kept = Memories.get_memory_by_id(id).content
        self.assertIn(kept, naps)
        self.assertEqual(self.rows[id]["text"], kept)
        self.assertEqual(len(memories._LINES), 0)

    def test_another_persons_memory_is_not_found_and_not_shown(self):
        self.embedder(Slow([1.0], nap=0))
        theirs = Memories.insert_new_memory("someone-else", "their secret tea")
        got = self.send(("POST", f"/memories/{theirs.id}/update", {"json": {"content": "x"}}))[0]
        self.assertEqual((got.status_code, "secret" in got.text), (404, False))
        self.assertEqual((Memories.get_memory_by_id(theirs.id).content, self.rows), ("their secret tea", {}))

    def test_a_memory_deleted_while_an_edit_is_embedded_stays_deleted(self):
        self.embedder(Slow([1.0], nap=0.2))
        id = self.add("old").id
        self.send(("POST", f"/memories/{id}/update", {"json": {"content": "new"}}), ("DELETE", f"/memories/{id}", {}))
        self.assertEqual(self.rows, {})

    def test_a_class_uploading_files_does_not_hold_up_a_memory(self):
        go = threading.Event()
        waiting = [INDEX_POOL.submit(go.wait, 10) for _ in range(40)]
        try:
            began = time.monotonic()
            self.assertEqual(self.send(("POST", "/memories/add", {"json": {"content": "tea"}}))[0].status_code, 200)
            self.assertLess(time.monotonic() - began, 5)
        finally:
            go.set()
        self.assertTrue(all(w.result() for w in waiting))


class OtherServers(Case):
    def answer(self, **body):
        return mock.Mock(json=lambda: body, status_code=200, headers={"content-type": "image/png"}, content=b"png",
                         iter_content=lambda chunk_size: [b"mp3"])

    def test_voices_and_models_to_speak_with(self):
        slow = Slow(self.answer(voices=[{"id": "v", "name": "V"}], models=[{"id": "m"}]))
        self.patch(audio, "requests", mock.Mock(get=slow))
        self.assertEqual(self.stays_free(slow, "GET", "/audio/voices").json(), {"voices": [{"id": "v", "name": "V"}]})
        self.assertEqual(self.stays_free(slow, "GET", "/audio/models").json(), {"models": [{"id": "m"}]})

    def test_speech_from_openai(self):
        slow = Slow(self.answer())
        self.patch(openai, "requests", mock.Mock(post=slow))
        with tempfile.TemporaryDirectory() as folder:
            self.patch(openai, "CACHE_DIR", openai.CACHE_DIR.__class__(folder))
            self.assertEqual(self.stays_free(slow, "POST", "/openai/audio/speech", json={"input": "hi"}).content, b"mp3")

    def test_what_a_person_may_ask_ollama(self):
        slow = Slow(self.answer(version="1", models=[], embedding=[1.0]))
        self.patch(ollama, "requests", mock.Mock(request=slow))
        self.patch(ollama, "get_all_models", mock.AsyncMock())
        self.app.state.OLLAMA_MODELS = {"m:latest": {"urls": [0]}}
        self.stays_free(slow, "GET", "/ollama/api/version/0")
        self.stays_free(slow, "GET", "/ollama/api/tags/0")
        self.stays_free(slow, "POST", "/ollama/api/show", json={"model": "m:latest"})
        self.stays_free(slow, "POST", "/ollama/api/embed", json={"model": "m", "input": ["a"]})
        self.stays_free(slow, "POST", "/ollama/api/embeddings", json={"model": "m", "prompt": "a"})

    def test_fetching_a_generated_image(self):
        slow = Slow(self.answer())
        made = self.answer(data=[{"url": "http://images/1.png"}])
        self.patch(images, "requests", mock.Mock(get=slow, post=lambda **k: made))
        self.patch(images, "upload_image", mock.AsyncMock(return_value="/files/1/content"))
        got = self.stays_free(slow, "POST", "/images/generations", json={"prompt": "a cat"})
        self.assertEqual(got.json(), [{"url": "/files/1/content"}])

    def test_signing_in(self):
        slow = Slow(self.user)
        self.patch(auths.Auths, "authenticate_user", slow)
        got = self.stays_free(slow, "POST", "/auths/signin", json={"email": "n@example.com", "password": "x"})
        self.assertEqual(got.json()["id"], self.user.id)

    def test_a_calendar_feed_on_the_home_page(self):
        for name, path in (("render_home", "/pages/home"), ("render_calendar", "/pages/calendar")):
            slow = self.patch(pages, name, Slow("<p>hi</p>"))
            self.patch(pages, "render_page", lambda **k: k["body"])
            self.patch(pages, "_page_headers", lambda request: {})
            self.assertEqual(self.stays_free(slow, "GET", path).text, "<p>hi</p>")

    def test_a_chat_does_not_run_the_installer_again(self):
        run = self.patch(plugin.subprocess, "check_call", mock.Mock(side_effect=[OSError("offline"), None]))
        self.patch(plugin, "_INSTALLED", set())
        with self.assertRaises(OSError):
            plugin.install_frontmatter_requirements("a, b==1")
        for wanted in ("a, b==1", "a", "b==1", ""):
            plugin.install_frontmatter_requirements(wanted)
        self.assertEqual(run.call_count, 2)

    def test_a_webhook(self):
        slow = Slow(self.answer())
        self.patch(webhook, "requests", mock.Mock(post=slow))

        async def hook():
            return await webhook.post_webhook("AI", "http://hook", "hi", {"action": "chat"})

        self.app.add_api_route("/hook", hook)
        self.assertIs(self.stays_free(slow, "GET", "/hook").json(), True)


if __name__ == "__main__":
    unittest.main()
