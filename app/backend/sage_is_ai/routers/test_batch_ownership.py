"""The batch routes refuse another person's file and knowledge base, and a generated
image is stored (routers/retrieval.py, knowledge.py, images.py).

    python3 -B -m unittest sage_is_ai.routers.test_batch_ownership
"""

import asyncio
import types
import unittest
import uuid
from unittest import mock

import sage_is_ai.config  # noqa: F401  (runs the migrations, so the tables exist)
from fastapi import FastAPI
from fastapi.testclient import TestClient

from sage_is_ai.models.files import FileForm, Files
from sage_is_ai.models.knowledge import KnowledgeForm, Knowledges
from sage_is_ai.routers import images, knowledge, retrieval
from sage_is_ai.utils.auth import get_verified_user


class BatchOwnership(unittest.TestCase):
    def setUp(self):
        self.save = mock.Mock(return_value=True)
        for target, name, value in ((retrieval, "save_docs_to_vector_db", self.save), (knowledge, "require_vector_db", mock.Mock())):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        app = FastAPI()
        app.include_router(retrieval.router, prefix="/retrieval")
        app.include_router(knowledge.router, prefix="/knowledge")
        self.user = types.SimpleNamespace(id="mallory", role="user")
        app.dependency_overrides[get_verified_user] = lambda: self.user
        self.client = TestClient(app)
        self.theirs, self.mine = self.file("owner"), self.file("mallory")
        self.their_base, self.my_base = self.base("owner"), self.base("mallory")

    def file(self, owner):
        return Files.insert_new_file(owner, FileForm(id=str(uuid.uuid4()), filename="notes.txt", path="x",
                                                     hash="before", data={"content": f"{owner}'s text"}, meta={}))

    def base(self, owner):
        return Knowledges.insert_new_knowledge(owner, KnowledgeForm(name="Base", description="", access_control={}))

    def batch(self, file, collection, **changes):
        body = {"files": [{**file.model_dump(), **changes}], "collection_name": collection}
        return self.client.post("/retrieval/process/files/batch", json=body)

    def test_a_strangers_file_keeps_its_text(self):
        got = self.batch(self.theirs, self.my_base.id, user_id="mallory", data={"content": "rewritten"})
        self.assertEqual(got.status_code, 403)
        kept = Files.get_file_by_id(self.theirs.id)
        self.assertEqual((kept.data["content"], kept.hash), ("owner's text", "before"))
        self.save.assert_not_called()

    def test_a_strangers_knowledge_base_takes_nothing(self):
        self.assertEqual(self.batch(self.mine, self.their_base.id).status_code, 403)
        self.save.assert_not_called()

    def test_one_refused_file_stops_the_whole_batch(self):
        body = {"files": [self.mine.model_dump(), self.theirs.model_dump()], "collection_name": self.my_base.id}
        self.assertEqual(self.client.post("/retrieval/process/files/batch", json=body).status_code, 403)
        self.save.assert_not_called()

    def test_ones_own_file_is_indexed_as_stored(self):
        got = self.batch(self.mine, self.my_base.id, user_id="owner", data={"content": "made up"})
        self.assertEqual(got.json()["results"][0]["status"], "completed")
        doc = self.save.call_args.kwargs["docs"][0]
        self.assertEqual((doc.page_content, doc.metadata["created_by"]), ("mallory's text", "mallory"))
        self.assertEqual(Files.get_file_by_id(self.mine.id).data["content"], "mallory's text")

    def test_a_strangers_file_is_not_copied_into_ones_own_base(self):
        add = lambda file: self.client.post(f"/knowledge/{self.my_base.id}/files/batch/add", json=[{"file_id": file.id}])
        self.assertEqual(add(self.theirs).status_code, 400)
        self.save.assert_not_called()
        self.assertEqual(add(self.mine).status_code, 200)
        self.assertEqual(Knowledges.get_knowledge_by_id(self.my_base.id).data["file_ids"], [self.mine.id])


class GeneratedImage(unittest.TestCase):
    def test_its_upload_is_waited_for(self):
        request = types.SimpleNamespace(app=types.SimpleNamespace(url_path_for=lambda name, id: f"/files/{id}/content"))
        with mock.patch.object(images, "upload_file", mock.AsyncMock(return_value=types.SimpleNamespace(id="f1"))):
            url = asyncio.run(images.upload_image(request, b"png", "image/png", {}, None))
        self.assertEqual(url, "/files/f1/content")
