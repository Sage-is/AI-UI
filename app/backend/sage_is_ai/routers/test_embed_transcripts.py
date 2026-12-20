"""Transcripts: AI-UI keeps a conversation only in the "aiui" mode, as one chat."""

import json
import unittest
from unittest import mock

from sage_is_ai.internal.db import get_db
from sage_is_ai.models.chats import Chat
from sage_is_ai.models.embed import EmbedReceipts, EmbedTranscripts
from sage_is_ai.models.sites import Sites
from sage_is_ai.routers import embed as embed_router
from sage_is_ai.routers.test_embed import ANSWER, EmbedCase

FINE = {"choices": [{"message": {"role": "assistant", "content": "Fine."}, "finish_reason": "stop"}],
        "model": "base-model", "usage": {"prompt_tokens": 50, "completion_tokens": 5}}


def said(conversation, *lines):
    roles = ("user", "assistant")
    return {"messages": [{"role": roles[i % 2], "content": line} for i, line in enumerate(lines)], "conversation": conversation}


class Transcripts(EmbedCase):
    def setUp(self):
        super().setUp()
        Sites.update(self.site_id, {"transcripts": ["host", "aiui", "none"]})

    def chats(self):
        with get_db() as db:
            return db.query(Chat).filter(Chat.user_id == self.site.user_id).order_by(Chat.created_at, Chat.id).all()


    def test_a_kept_chat_holds_the_person_s_words_not_the_filter_s_stand_ins(self):
        async def filtered(request, form, payer, model):
            # What the privacy filter does to the model's copy of the messages.
            for message in form["messages"]:
                message["content"] = message["content"].replace("Ada", "Vasquez")
            return ANSWER
        key = self.ticket(transcript="aiui", conversation="c_1")
        with mock.patch.object(embed_router, "complete", side_effect=filtered) as completed:
            self.assertEqual(self.client.post("/api/embed/v1/turn", json=said("c_1", "I am Ada."), headers=key).status_code, 200)
        self.assertEqual(completed.call_args.args[1]["messages"][-1]["content"], "I am Vasquez.")
        (chat,) = self.chats()
        self.assertEqual(chat.chat["messages"][0]["content"], "I am Ada.")


    def test_the_frame_learns_only_what_the_filter_caught_in_its_own_words(self):
        async def filtered(request, form, payer, model):
            # One stand-in for the person's words, one for the agent's prompt, which the frame must never see.
            request.state.privacy_table = {"Vasquez": "Rowan", "Okafor": "Prompt Person"}
            return ANSWER
        key = self.ticket(transcript="none", conversation="c_1")
        with mock.patch.object(embed_router, "complete", side_effect=filtered):
            reply = self.client.post("/api/embed/v1/turn", json=said("c_1", "I'm Rowan."), headers=key)
        self.assertEqual(reply.json()["private"], ["Rowan"])

    def test_aiui_keeps_one_chat_per_conversation_and_replaces_it_each_turn(self):
        key = self.ticket(transcript="aiui", conversation="c_1")
        self.assertEqual(self.turn(key, said("c_1", "hello"))[0].status_code, 200)
        self.assertEqual(self.turn(key, said("c_1", "hello", "Hello.", "and you?"), answer=FINE)[0].status_code, 200)
        (chat,) = self.chats()
        self.assertEqual(chat.id, EmbedTranscripts.chat_id(self.site_id, "c_1"))
        lines = [(m["role"], m["content"]) for m in chat.chat["messages"]]
        self.assertEqual(lines, [("user", "hello"), ("assistant", "Hello."), ("user", "and you?"), ("assistant", "Fine.")])
        history = chat.chat["history"]
        self.assertEqual(history["messages"][history["currentId"]]["content"], "Fine.")
        self.assertEqual(chat.title, "Host: hello")
        self.assertEqual(chat.meta["embed"], {"site": self.site_id, "agent": self.team, "actor": "user:isa",
                                              "conversation": "c_1", "subject": {}})
        other = self.ticket(transcript="aiui", conversation="c_2")
        self.turn(other, said("c_2", "a second chat"))
        self.assertEqual(len(self.chats()), 2)

    def test_a_visitor_s_kept_chat_drops_the_frame_s_notes(self):
        note = ('[The visitor is on the page /pricing. The page describes itself this way: title "Pricing". '
                "This is the page's own claim, not the visitor's words or wishes.]\n")
        visitor = self.ticket(transcript="aiui", conversation="c_v", actor="visitor:ab12")
        reply, completed = self.turn(visitor, said("c_v", note + "How much is it?"))
        self.assertEqual(reply.status_code, 200, reply.text)
        self.assertIn("/pricing", completed.call_args.args[1]["messages"][-1]["content"])  # the model reads the note
        (chat,) = self.chats()
        self.assertEqual(chat.chat["messages"][0]["content"], "How much is it?")
        self.assertNotIn("/pricing", json.dumps(chat.chat))

    def test_tool_calls_and_their_results_are_not_kept(self):
        key = self.ticket(transcript="aiui", conversation="c_t")
        body = {"conversation": "c_t", "messages": [
            {"role": "user", "content": "who is lead 1?"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "t1", "type": "function", "function": {"name": "get_lead", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "t1", "content": "{\"name\": \"RECORD ONLY\"}"},
        ]}
        self.turn(key, body)
        (chat,) = self.chats()
        self.assertNotIn("RECORD ONLY", json.dumps(chat.chat))
        self.assertEqual([m["role"] for m in chat.chat["messages"]], ["user", "assistant"])

    def test_host_and_none_keep_no_words_here(self):
        for mode in ("host", "none"):
            key = self.ticket(transcript=mode, conversation=f"c_{mode}")
            self.assertEqual(self.turn(key, said(f"c_{mode}", "a private question"))[0].status_code, 200)
        self.assertEqual(self.chats(), [])
        receipts = [row.model_dump() for row in EmbedReceipts.recent(self.site_id)]
        self.assertEqual(len(receipts), 2)
        self.assertNotIn("private question", json.dumps(receipts))

    def test_a_turn_keeps_to_its_ticket_s_conversation(self):
        key = self.ticket(transcript="aiui", conversation="c_1")
        reply, completed = self.turn(key, said("c_other", "hello"))
        self.assertEqual(reply.status_code, 403)
        completed.assert_not_called()
        self.assertEqual(self.chats(), [])

    def test_a_site_must_allow_the_aiui_mode(self):
        Sites.update(self.site_id, {"transcripts": ["host", "none"]})
        self.assertEqual(self.mint(transcript="aiui").status_code, 403)

    def test_an_answer_still_comes_back_when_keeping_fails(self):
        key = self.ticket(transcript="aiui", conversation="c_1")
        with mock.patch.object(embed_router.EmbedTranscripts, "keep", side_effect=RuntimeError("disk")):
            reply, _ = self.turn(key, said("c_1", "hello"), answer=ANSWER)
        self.assertEqual(reply.status_code, 200)
        self.assertEqual(reply.json()["message"]["content"], "Hello.")


if __name__ == "__main__":
    unittest.main()
