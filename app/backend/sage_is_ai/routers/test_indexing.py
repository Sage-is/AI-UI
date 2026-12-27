"""Indexing keeps the box up, embeds each chunk once and finishes what a restart cut (2026-12-22).

One 130,000-character file held the event loop past the health check and took
sage.startr.cloud down twice (2026-10-24, 2026-12-21). Every file was also embedded
twice, for its own collection and for its knowledge base. Runs inside the image:
    python3 -B -m unittest sage_is_ai.routers.test_indexing
"""

import asyncio
import threading
import time
import types
import unittest
from unittest import mock

from langchain_core.documents import Document

from sage_is_ai.retrieval import utils as search
from sage_is_ai.retrieval.vector import factory
from sage_is_ai.retrieval.vector.main import GetResult, SearchResult
from sage_is_ai.routers import retrieval as route

TEXT = "\n".join(f"line {n} of a long file about nothing much" for n in range(400))


class Splitter:
    """Stands in for langchain's, which rides a Sprig the bare image lacks."""

    def __init__(self, chunk_size, **_):
        self.size = chunk_size

    def split_documents(self, docs):
        return [
            Document(page_content=d.page_content[i : i + self.size], metadata=d.metadata)
            for d in docs
            for i in range(0, len(d.page_content), self.size)
        ]


class Store:
    """The vector client's few calls, in a dict."""

    def __init__(self):
        self.rows = {}

    def _match(self, name, where):
        rows = self.rows.get(name, {}).values()
        return [r for r in rows if all(r["metadata"].get(k) == v for k, v in where.items())]

    def has_collection(self, collection_name):
        return collection_name in self.rows

    def delete_collection(self, collection_name):
        self.rows.pop(collection_name)

    def query(self, collection_name, filter, limit=None):
        if collection_name not in self.rows:
            return None
        found = self._match(collection_name, filter)
        return GetResult(
            ids=[[r["id"] for r in found]],
            documents=[[r["text"] for r in found]],
            metadatas=[[r["metadata"] for r in found]],
        )

    def count(self, collection_name, filter):
        return len(self._match(collection_name, filter))

    def get(self, collection_name):
        return self.query(collection_name, {})

    def search(self, collection_name, vectors, limit):
        """The rows in the order they were saved, as if the first were the nearest."""
        found = self._match(collection_name, {})[:limit]
        return SearchResult(
            ids=[[r["id"] for r in found]],
            documents=[[r["text"] for r in found]],
            metadatas=[[r["metadata"] for r in found]],
            distances=[[1.0] * len(found)],
        )

    def vectors(self, name, where):
        return [(r["text"], r["metadata"], r["vector"]) for r in self._match(name, where)]

    def upsert(self, collection_name, items):
        self.rows.setdefault(collection_name, {}).update({i["id"]: i for i in items})

    insert = upsert

    def delete(self, collection_name, filter):
        for r in self._match(collection_name, filter):
            del self.rows[collection_name][r["id"]]


class Indexing(unittest.TestCase):
    def setUp(self):
        self.store, self.embedded, self.die_after = Store(), [], None
        self.same_text = []  # ids of the files holding the text
        files = mock.Mock(get_ids_by_hash=lambda digest: self.same_text)
        self.config = types.SimpleNamespace(
            TEXT_SPLITTER="", CHUNK_SIZE=500, CHUNK_OVERLAP=0,
            RAG_EMBEDDING_ENGINE="openai", RAG_EMBEDDING_MODEL="m1", RAG_EMBEDDING_BATCH_SIZE=1,
            RAG_OPENAI_API_BASE_URL="", RAG_OPENAI_API_KEY="", BYPASS_EMBEDDING_AND_RETRIEVAL=False,
            AI_PARSE_ENABLED=False,
        )
        state = types.SimpleNamespace(config=self.config, ef=None)
        self.request = types.SimpleNamespace(app=types.SimpleNamespace(state=state))
        for target, name, value in (
            (factory, "VECTOR_DB_CLIENT", self.store),
            (route, "Files", files),
            (route, "RecursiveCharacterTextSplitter", Splitter),
            (route, "_require_text_splitters", lambda: None),
            (route, "get_embedding_function", lambda *a, **k: self.embed),
        ):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def embed(self, texts, prefix=None, user=None):
        if self.die_after is not None and len(self.embedded) >= self.die_after:
            raise RuntimeError("the box restarted")
        self.embedded += texts
        return [[float(len(t)), 1.0] for t in texts]

    def save(self, name="file-f1", text=TEXT, digest="h1", file_id="f1", **options):
        doc = Document(page_content=text, metadata={"file_id": file_id})
        return route.save_docs_to_vector_db(
            self.request, [doc], name, {"file_id": file_id, "hash": digest}, **options
        )

    def cut_off(self, after=16, **where):
        """A restart: nothing cleans up, the rows saved so far stay."""
        self.die_after = after
        with self.assertRaises(RuntimeError), mock.patch.object(self.store, "delete"):
            self.save(**where)
        self.die_after = None
        done, self.embedded = len(self.embedded), []
        return done

    @property
    def total(self):
        return -(-len(TEXT) // self.config.CHUNK_SIZE)

    def test_a_cut_off_file_resumes_with_the_missing_chunks_only(self):
        done = self.cut_off()
        self.assertEqual(done, 16)
        self.assertEqual(len(self.store.rows["file-f1"]), 16)
        self.assertTrue(self.save())
        self.assertEqual(len(self.embedded), self.total - 16)
        texts = [r["text"] for r in self.store.rows["file-f1"].values()]
        self.assertEqual("".join(texts), TEXT)

    def found(self, k=3):
        """The texts a search of the knowledge base gives, by each of its three ways."""
        near = search.query_doc("kb", [1.0, 1.0], k).documents[0]
        retriever = search.VectorSearchRetriever(
            collection_name="kb", embedding_function=lambda q, prefix: [1.0, 1.0], top_k=k
        )
        self.assertEqual([d.page_content for d in retriever.invoke("hi")], near)
        whole = search.get_doc("kb")
        self.assertEqual((whole.documents[0] if whole else [])[:k], near)
        return near

    def test_half_a_file_is_not_found_until_a_retry_finishes_it(self):
        self.cut_off(name="kb", add=True)
        self.assertEqual((len(self.store.rows["kb"]), self.found()), (16, []))
        self.save("kb", add=True)
        self.assertEqual(len(self.embedded), self.total - 16)
        self.assertEqual(self.found(), [TEXT[i : i + 500] for i in (0, 500, 1000)])

    def test_half_a_file_takes_no_finished_files_place(self):
        self.cut_off(name="kb", add=True)
        self.save("kb", text="b" * 900, digest="h2", file_id="f2", add=True)
        self.store.upsert("kb", [{"id": "old", "text": "old", "vector": [1.0], "metadata": {"hash": "h0"}}])
        self.store.upsert("kb", [{"id": "plain", "text": "plain", "vector": [1.0], "metadata": {}}])
        self.assertEqual(self.found(4), ["b" * 500, "b" * 400, "old", "plain"])

    def test_a_file_being_indexed_now_is_found_once_it_is_whole(self):
        seen = []

        def wanted():
            if "kb" in self.store.rows:
                seen.append(self.found())
            return True

        self.save("kb", add=True, wanted=wanted)
        self.assertEqual((any(seen), len(seen), len(self.found())), (False, 4, 3))

    def test_a_store_that_cannot_count_hides_nothing(self):
        self.cut_off(name="kb", add=True)
        with mock.patch.object(self.store, "count", lambda *a: None):
            self.assertEqual(len(self.found()), 3)

    def test_a_knowledge_base_uses_the_uploads_vectors(self):
        self.save()
        self.embedded = []
        self.save("kb", add=True)
        self.assertEqual(self.embedded, [])
        self.assertEqual(len(self.store.rows["kb"]), self.total)

    def test_a_finished_file_is_still_a_duplicate(self):
        self.save("kb", add=True)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.save("kb", add=True)

    def test_rows_from_before_the_count_are_a_finished_file(self):
        self.store.upsert("kb", [{"id": "old", "text": "x", "vector": [1.0], "metadata": {"hash": "h1"}}])
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            self.save("kb", add=True)

    def test_a_failed_add_leaves_nothing_in_the_knowledge_base(self):
        self.die_after = 16
        with self.assertRaises(RuntimeError):
            self.save("kb", add=True)
        self.assertEqual(self.store.rows["kb"], {})

    def test_a_retry_with_other_text_replaces_a_cut_off_upload(self):
        self.cut_off()
        self.save(text="read another way", digest="h2")
        self.assertEqual([r["text"] for r in self.store.rows["file-f1"].values()], ["read another way"])

    def test_a_file_changed_meanwhile_saves_nothing_more(self):
        turns = iter([True, False])
        with self.assertRaisesRegex(ValueError, "changed or removed"):
            self.save(wanted=lambda: next(turns))
        self.assertEqual(len(self.store.rows["file-f1"]), 8)

    def test_rows_cleared_under_a_running_save_are_put_back(self):
        turns = iter(range(99))

        def wanted():
            if next(turns) == 3:  # the same edit saved again: the route clears first
                self.store.rows["kb"].clear()
            return True

        self.save("kb", add=True, wanted=wanted)
        self.assertEqual(len(self.store.rows["kb"]), self.total)
        self.assertEqual(len(self.embedded), self.total)

    def test_an_add_does_not_write_an_old_text_over_an_edit(self):
        old = types.SimpleNamespace(id="f1", user_id="u1", filename="a", path=None, meta={}, data={"content": "old"}, hash="x")
        new = types.SimpleNamespace(**{**vars(old), "data": {"content": "new"}, "hash": route.calculate_sha256_string("new")})
        reads, files = iter([old]), mock.Mock(get_ids_by_hash=lambda h: [])
        files.get_file_by_id = lambda i: next(reads, new)
        with mock.patch.multiple(route, Files=files, Knowledges=mock.Mock(), can_write_collection=lambda *a: True, file_allows=lambda *a: True):
            asyncio.run(route.process_file(self.request, route.ProcessFileForm(file_id="f1", collection_name="kb"), user=None))
        files.update_file_data_by_id.assert_called_once_with("f1", {"content": "new"})
        self.assertEqual([r["text"] for r in self.store.rows["kb"].values()], ["new"])

    def test_wanted_means_same_text_and_a_living_collection(self):
        file = types.SimpleNamespace(hash="h1")
        with mock.patch.object(route, "Files", mock.Mock(get_file_by_id=lambda i: file if i == "f1" else None)), mock.patch.object(
            route, "Knowledges", mock.Mock(get_knowledge_by_id=lambda i: {} if i == "kb" else None)
        ):
            self.assertTrue(route._still_wanted("f1", "h1", "file-f1"))
            self.assertTrue(route._still_wanted("f1", "h1", "kb"))
            for args in (("f1", "h2", "kb"), ("gone", "h1", "kb"), ("f1", "h1", "deleted-kb")):
                self.assertFalse(route._still_wanted(*args))

    def test_a_repair_embeds_everything_again(self):
        self.save()
        self.embedded = []
        self.save("kb", add=True, reuse=False)
        self.assertEqual(len(self.embedded), self.total)

    def test_the_same_text_from_someone_else_is_embedded_once(self):
        self.save("file-f1")
        self.embedded, self.same_text = [], ["f1", "f2"]
        self.save("file-f2", file_id="f2")
        self.assertEqual(self.embedded, [])
        self.assertEqual({r["metadata"]["file_id"] for r in self.store.rows["file-f2"].values()}, {"f2"})

    def together(self, jobs):
        """Run the saves side by side; the order they finish in."""
        order, embed = [], self.embed

        def slow(texts, **k):
            time.sleep(0.01)
            return embed(texts)

        def go(file_id, options):
            self.save(f"file-{file_id}", file_id=file_id, **options)
            order.append(file_id)

        with mock.patch.object(self, "embed", slow):
            threads = [threading.Thread(target=go, args=job) for job in jobs]
            for thread in threads:
                thread.start()
                time.sleep(0.003)
            for thread in threads:
                thread.join()
        self.assertEqual((route._INDEXING, route._TURNS._left, route.PROGRESS), ({}, {}, {}))
        return order

    def test_a_class_uploading_one_handout_embeds_it_once(self):
        ids = [f"p{n}" for n in range(12)]
        self.same_text = ids
        self.together([(i, {}) for i in ids])
        self.assertEqual(len(self.embedded), self.total)

    def test_the_file_with_the_least_left_goes_first(self):
        jobs = [(i, {"text": i + TEXT, "digest": i}) for i in ("long1", "long2", "long3")]
        order = self.together(jobs + [("small", {"text": "tiny", "digest": "s"})])
        self.assertEqual(order, ["small", "long1", "long2", "long3"])

    def test_a_new_model_or_new_text_embeds_again(self):
        self.save()
        self.embedded, self.config.RAG_EMBEDDING_MODEL = [], "m2"
        self.save("kb", add=True)
        self.assertEqual(len(self.embedded), self.total)
        self.embedded = []
        self.save("kb", text="brand new", digest="h2", add=True)
        self.assertEqual(self.embedded, ["brand new"])

    def test_new_chunk_settings_replace_a_cut_off_files_chunks(self):
        self.cut_off(name="kb", add=True)
        self.config.CHUNK_SIZE = 900
        self.save("kb", add=True)
        texts = [r["text"] for r in self.store.rows["kb"].values()]
        self.assertEqual("".join(texts), TEXT)

    def test_a_second_upload_takes_over_a_cut_off_one(self):
        self.cut_off(name="kb", add=True)
        self.save("kb", file_id="f2", add=True)
        owners = {r["metadata"]["file_id"] for r in self.store.rows["kb"].values()}
        self.assertEqual((owners, len(self.store.rows["kb"])), ({"f2"}, self.total))

    def test_the_same_file_is_not_indexed_twice_at_once(self):
        inside, go = threading.Event(), threading.Event()
        embed = self.embed

        def slow(texts, **k):
            inside.set()
            go.wait(5)
            return embed(texts)

        with mock.patch.object(self, "embed", slow):
            first = threading.Thread(target=self.save)
            first.start()
            inside.wait(5)
            with self.assertRaisesRegex(ValueError, "being indexed already"):
                self.save()
            go.set()
            first.join()
        self.assertEqual(len(self.store.rows["file-f1"]), self.total)
        self.assertEqual(route._INDEXING, {})

    def process(self, **form):
        file = types.SimpleNamespace(
            id="f1", user_id="u1", filename="a.txt", path=None, meta={}, data={"content": TEXT}
        )
        file.hash = route.calculate_sha256_string(TEXT)
        with mock.patch.object(route, "Files", mock.Mock(get_file_by_id=lambda i: file, get_ids_by_hash=lambda h: [])), mock.patch.object(
            route, "Knowledges", mock.Mock()
        ), mock.patch.object(route, "can_write_collection", lambda *a: True
        ), mock.patch.object(route, "file_allows", lambda *a: True):
            return asyncio.run(self.watched(route.ProcessFileForm(file_id="f1", **form)))

    async def watched(self, form):
        """process_file, with the longest the event loop went without a turn."""
        worst, last = 0.0, time.monotonic()
        user = types.SimpleNamespace(id="u1", role="user")
        job = asyncio.ensure_future(route.process_file(self.request, form, user=user))
        while not job.done():
            await asyncio.sleep(0.01)
            worst, last = max(worst, time.monotonic() - last), time.monotonic()
        await job
        return worst

    def test_the_event_loop_keeps_turning_while_a_file_is_indexed(self):
        embed = self.embed

        def slow(texts, **k):
            time.sleep(0.4)
            return embed(texts)

        self.config.CHUNK_SIZE = 2000
        with mock.patch.object(self, "embed", slow):
            self.assertLess(self.process(), 0.3)

    def test_a_cut_off_upload_is_never_copied_as_the_whole_file(self):
        self.cut_off()
        self.process(collection_name="kb")
        texts = [r["text"] for r in self.store.rows["kb"].values()]
        self.assertEqual("".join(texts), TEXT)
        self.assertEqual(len(self.embedded), self.total - 16)


class Background(unittest.TestCase):
    """Files added to a knowledge base are indexed after the upload has answered."""

    def setUp(self):
        from sage_is_ai.routers import knowledge

        self.k, self.data = knowledge, {"file_ids": [], "pending": []}
        self.metas = {}
        self.user = types.SimpleNamespace(id="u1", role="user")

        def read(id):
            if id != "kb":
                return None
            row = types.SimpleNamespace(id="kb", user_id="u1", data=dict(self.data), access_control={})
            row.model_dump = lambda: {}
            return row

        def write(id, data):
            self.data = data
            return read(id)

        rows = lambda ids: [types.SimpleNamespace(id=i, meta=self.metas[i]) for i in ids if i in self.metas]
        files = mock.Mock(
            get_file_by_id=lambda i: types.SimpleNamespace(id=i, user_id="u1", meta=self.metas[i], data={"content": "x"}) if i in self.metas else None,
            get_file_metadatas_by_ids=rows,
            update_file_metadata_by_id=lambda i, m: self.metas[i].update(m),
            delete_file_by_id=lambda i: self.metas.pop(i, None),
        )

        async def work(*a):
            await asyncio.sleep(0.05)

        self.process = mock.AsyncMock(side_effect=work)

        async def store(request, file, metadata=None, process=True, user=None):
            self.assertFalse(process)
            self.metas[file.filename] = {"name": file.filename}
            return types.SimpleNamespace(id=file.filename, filename=file.filename)

        patcher = mock.patch.multiple(
            knowledge, Files=files, process_upload=self.process, process_file=mock.AsyncMock(), upload_file=store,
            Knowledges=mock.Mock(get_knowledge_by_id=read, update_knowledge_data_by_id=write),
            require_vector_db=lambda: None, KnowledgeFilesResponse=mock.Mock(), _JOBS={},
            Users=mock.Mock(get_user_by_id=lambda i: types.SimpleNamespace(id=i, role="user")),
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    async def add(self, name, body=b"text"):
        import io

        from fastapi import UploadFile

        return await self.k.upload_file_to_knowledge(
            None, "kb", UploadFile(io.BytesIO(body), filename=name), metadata=None, user=self.user
        )

    async def settle(self):
        while self.k._TASKS:
            await asyncio.sleep(0.001)

    async def states(self):
        return [(f.id, f.state) for f in await self.k.get_indexing_files("kb", user=self.user)]

    def test_it_answers_at_once_and_lists_the_file_when_done(self):
        async def run():
            await self.add("a")
            await self.add("b", b"other")
            before = await self.states()
            await self.settle()
            return before, await self.states()

        self.assertEqual(asyncio.run(run()), ([("a", "indexing"), ("b", "indexing")], []))
        self.assertEqual((sorted(self.data["file_ids"]), self.data["pending"]), (["a", "b"], []))

    def test_the_same_file_sent_twice_at_once_is_stored_once(self):
        store = self.k.upload_file

        async def slow(*a, **k):
            await asyncio.sleep(0.02)
            return await store(*a, **k)

        async def run():
            with mock.patch.object(self.k, "upload_file", slow):
                both = await asyncio.gather(self.add("a"), self.add("again"), return_exceptions=True)
            await self.settle()
            return both

        first, second = asyncio.run(run())
        self.assertEqual((first.state, second.status_code), ("indexing", 409))
        self.assertIn("being added", second.detail)
        self.assertEqual((list(self.metas), self.k._ARRIVING), (["a"], set()))

    def test_a_reset_calls_the_job_off(self):
        async def run():
            await self.add("a")
            self.data = {"file_ids": []}
            await self.settle()

        asyncio.run(run())
        self.assertEqual(self.data["file_ids"], [])
        self.k.process_file.assert_not_awaited()

    def test_a_new_knowledge_base_takes_no_list_of_files(self):
        form = self.k.KnowledgeForm(name="n", description="d", data={"file_ids": ["theirs"]})
        admin = types.SimpleNamespace(id="u1", role="admin")
        asyncio.run(self.k.create_new_knowledge(None, form, user=admin))
        self.assertIsNone(self.k.Knowledges.insert_new_knowledge.call_args.args[1].data)

    def test_a_failure_shows_its_words_and_can_be_retried(self):
        async def run():
            self.process.side_effect = ValueError("no embedder")
            await self.add("a")
            await self.settle()
            shown = await self.k.get_indexing_files("kb", user=self.user)
            self.assertEqual((shown[0].state, shown[0].error), ("failed", "no embedder"))
            self.process.side_effect = None
            await self.k.retry_indexing_file(None, "kb", "a", user=self.user)
            await self.settle()

        asyncio.run(run())
        self.assertEqual(self.data["file_ids"], ["a"])

    def test_after_a_restart_it_reads_interrupted_and_waits_for_a_person(self):
        self.metas["a"], self.data["pending"] = {"name": "a"}, ["a"]
        self.assertEqual(asyncio.run(self.states()), [("a", "interrupted")])

    def test_the_same_file_is_refused_with_the_reason(self):
        async def run():
            await self.add("a")
            with self.assertRaises(self.k.HTTPException) as coming:
                await self.add("again")
            await self.settle()
            with self.assertRaises(self.k.HTTPException) as there:
                await self.add("again")
            return coming.exception.detail, there.exception.detail

        coming, there = asyncio.run(run())
        self.assertIn("being added", coming)
        self.assertIn("already in", there)

    def test_a_stranger_can_do_none_of_it(self):
        self.user = types.SimpleNamespace(id="u2", role="user")
        for call in (
            lambda: self.add("a"), self.states,
            lambda: self.k.check_same_file("kb", "0" * 64, user=self.user),
            lambda: self.k.retry_indexing_file(None, "kb", "a", user=self.user),
        ):
            with self.assertRaises(self.k.HTTPException):
                asyncio.run(call())
        self.assertEqual(self.metas, {})

    def test_removing_needs_the_file_to_be_in_this_knowledge_base(self):
        self.metas["mine"], self.metas["theirs"] = {}, {}
        self.data["pending"] = ["mine"]
        form = self.k.KnowledgeFileIdForm
        with mock.patch.object(factory, "VECTOR_DB_CLIENT", mock.Mock()):
            with self.assertRaises(self.k.HTTPException):
                self.k.remove_file_from_knowledge_by_id("kb", form(file_id="theirs"), user=self.user)
            self.k.remove_file_from_knowledge_by_id("kb", form(file_id="mine"), user=self.user)
        self.assertEqual((list(self.metas), self.data["pending"]), (["theirs"], []))


if __name__ == "__main__":
    unittest.main()
